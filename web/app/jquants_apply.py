"""J-Quants蓄積分の本体DBへの反映（#502）。

夜間バッチ／手動取得（fetch_service.fetch_all）から呼ばれ、
解析用DBの銘柄マスタと財務サマリー最新予想を本体DBへ反映する。

- 銘柄名・市場・業種: 登録済み全銘柄のうちマスタにあるものだけ
  更新する。マスタに無い銘柄（東証以外・上場直後など）は相場表
  由来マスタ（quotation_master）で市場・業種だけを埋める。
  市場間の優先は東証＞名証＞福証＞札証で、銘柄名は略称で
  上書きしない。業種が無いカテゴリでは既存の業種を消さない。
  業種が「その他」の銘柄は既存の業種（REIT等）を残す。
- 配当予想: 保有銘柄と配当・優待マスタ登録済み銘柄の
  dividend_benefits を更新し、開示日を保持する。購入候補は
  マスタへ入れず、日次スナップショット側だけ更新する。
  J-Quantsに予想が無い銘柄の既存値は消さない。
- 日次スナップショット: 保有＋候補の最新行に配当予想・配当
  利回り・PER（終値÷予想EPS）・開示日を反映する。PBR・自己
  資本比率・時価総額・ROEは、配当予想の有無にかかわらず財務
  サマリーから計算して反映し（jquants_indicators）、項目ごとの
  開示日も保持する。計算できない項目はNULLへ上書きし、古い
  Yahoo値を引き継がない。
"""
from app.jquants_fins import forecast_inputs, latest_forecast
from app.jquants_indicators import latest_indicators
from app.jquants_master import industry_label, list_latest_master, market_label


_QUOTATION_PRIORITY = {"東証": 0, "名証": 1, "福証": 2, "札証": 3}


def _quotation_master_by_code(main_conn):
    """相場表由来マスタを市場間優先で1銘柄1行に絞って返す。"""
    best = {}
    for row in main_conn.execute(
            "SELECT code, market, segment, industry, snap_date"
            " FROM quotation_master").fetchall():
        current = best.get(row["code"])
        if current is None or _QUOTATION_PRIORITY[row["market"]] \
                < _QUOTATION_PRIORITY[current["market"]]:
            best[row["code"]] = row
    return best


def _apply_quotation_master(main_conn, stock, quotation):
    """J-Quantsマスタに無い銘柄の市場・業種を相場表由来で埋める。"""
    market = quotation["market"]
    if quotation["segment"]:
        market = f"{market}（{quotation['segment']}）"
    fetched_on = quotation["snap_date"] if quotation["industry"] else None
    main_conn.execute(
        "UPDATE stocks SET market = %s,"
        " industry = COALESCE(%s, industry),"
        " industry_fetched_on = COALESCE(%s, industry_fetched_on)"
        " WHERE code = %s",
        (market, quotation["industry"], fetched_on, stock["code"]))


def _apply_master(main_conn, master_by_code):
    """銘柄名・市場・業種を反映し、更新した銘柄数を返す。"""
    updated = 0
    quotation_by_code = _quotation_master_by_code(main_conn)
    stocks = main_conn.execute(
        "SELECT code, industry FROM stocks").fetchall()
    for stock in stocks:
        master = master_by_code.get(stock["code"])
        if master is None:
            quotation = quotation_by_code.get(stock["code"])
            if quotation is not None:
                _apply_quotation_master(main_conn, stock, quotation)
                updated += 1
            continue
        industry = industry_label(master)
        if industry == "その他" and stock["industry"]:
            industry = stock["industry"]
        main_conn.execute(
            "UPDATE stocks SET name = %s, market = %s,"
            " industry = COALESCE(%s, industry),"
            " industry_fetched_on = %s WHERE code = %s",
            (master["name"], market_label(master), industry,
             master["as_of_date"], stock["code"]))
        updated += 1
    return updated


def _record_change(main_conn, run_id, code, old, new):
    if old is not None and float(old) != float(new):
        main_conn.execute(
            "INSERT INTO dividend_changes(run_id, code, old_div, new_div)"
            " VALUES (%s, %s, %s, %s)", (run_id, code, old, new))


def _apply_dividend_master(main_conn, code, dividend, disc_date, run_id):
    old = main_conn.execute(
        "SELECT dividend_forecast FROM dividend_benefits"
        " WHERE code = %s", (code,)).fetchone()
    if old is not None:
        _record_change(main_conn, run_id, code,
                       old["dividend_forecast"], dividend)
    main_conn.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto, dividend_disc_date) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (code) DO UPDATE SET"
        " dividend_forecast = EXCLUDED.dividend_forecast,"
        " dividend_auto = EXCLUDED.dividend_auto,"
        " dividend_disc_date = EXCLUDED.dividend_disc_date",
        (code, dividend, dividend, disc_date))


def _apply_snapshot(main_conn, analysis_conn, code, dividend,
                    disc_date, eps, record_change, run_id):
    """最新行へ配当予想（ある場合）と指標を反映する。

    指標は配当予想の有無にかかわらず毎回反映し、計算できない
    項目はNULLへ上書きする。配当予想が無い場合は配当まわりの
    列には触らない（既存値を消さない）。
    """
    snap = main_conn.execute(
        "SELECT snap_date, close_price, dividend_forecast"
        " FROM daily_snapshots WHERE code = %s"
        " ORDER BY snap_date DESC LIMIT 1", (code,)).fetchone()
    if snap is None:
        return
    indicators = latest_indicators(
        analysis_conn, code, snap["close_price"])
    sets = ("pbr = %s, pbr_disc_date = %s, equity_ratio = %s,"
            " equity_ratio_disc_date = %s, market_cap_m = %s,"
            " market_cap_disc_date = %s, roe = %s,"
            " roe_disc_date = %s")
    params = [indicators["pbr"], indicators["pbr_disc_date"],
              indicators["equity_ratio"],
              indicators["equity_ratio_disc_date"],
              indicators["market_cap_m"],
              indicators["market_cap_disc_date"],
              indicators["roe"], indicators["roe_disc_date"]]
    if dividend is not None:
        if record_change:
            _record_change(main_conn, run_id, code,
                           snap["dividend_forecast"], dividend)
        close = float(snap["close_price"]) if snap["close_price"] else None
        yield_pct = dividend / close * 100 if close else None
        per = close / eps if close and eps and eps > 0 else None
        sets += (", dividend_forecast = %s, dividend_yield = %s,"
                 " per = %s, dividend_disc_date = %s")
        params += [dividend, yield_pct, per, disc_date]
    main_conn.execute(
        f"UPDATE daily_snapshots SET {sets}"
        " WHERE code = %s AND snap_date = %s",
        (*params, code, snap["snap_date"]))


def apply_jquants_updates(main_conn, analysis_conn, *, run_id=None,
                          progress=None):
    """J-Quants蓄積分を反映し、{ok, ng, first_error} を返す。

    対象は保有＋購入候補。銘柄単位の失敗は数えて続け、全体は
    落とさない。progress(code) は進捗記録用に銘柄ごとに呼ぶ。
    """
    _apply_master(main_conn, list_latest_master(analysis_conn))
    holding_codes = {
        r["code"] for r in main_conn.execute(
            "SELECT DISTINCT code FROM holdings").fetchall()}
    master_codes = {
        r["code"] for r in main_conn.execute(
            "SELECT code FROM dividend_benefits").fetchall()}
    targets = [r["code"] for r in main_conn.execute(
        "SELECT code FROM ("
        " SELECT DISTINCT code FROM holdings"
        " UNION SELECT code FROM candidates) ORDER BY code").fetchall()]
    ok = ng = 0
    first_error = None
    for code in targets:
        try:
            row = latest_forecast(analysis_conn, code)
            inputs = forecast_inputs(row) if row is not None else None
            dividend = inputs["dividend_annual"] if inputs else None
            disc_date = eps = None
            if dividend is not None:
                dividend = float(dividend)
                disc_date = inputs["dividend_disc_date"]
                eps = inputs["eps"]
                eps = float(eps) if eps is not None else None
                if code in holding_codes or code in master_codes:
                    _apply_dividend_master(
                        main_conn, code, dividend, disc_date, run_id)
            _apply_snapshot(
                main_conn, analysis_conn, code, dividend, disc_date,
                eps,
                record_change=code not in holding_codes
                and code not in master_codes,
                run_id=run_id)
            ok += 1
        except Exception as e:
            ng += 1
            if first_error is None:
                first_error = f"{type(e).__name__}: {e}"[:120]
        if progress is not None:
            progress(code)
    main_conn.commit()
    return {"ok": ok, "ng": ng, "first_error": first_error,
            "total": len(targets)}
