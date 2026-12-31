"""J-Quants蓄積分の本体DBへの反映（#502）。

夜間バッチ／手動取得（fetch_service.fetch_all）から呼ばれ、
解析用DBの銘柄マスタと財務サマリー最新予想を本体DBへ反映する。

- 銘柄名・市場・業種: 名前の正はEDINET蓄積の発行者本人の
  最新提出の提出者名（法人格除去、
  stock_resolve.edinet_formal_name、Issue #631）で、登録済み
  全銘柄を対象に更新する。EDINETで引けない銘柄だけ、
  J-Quantsマスタにあるものはマスタの名前で補い、マスタにも
  無いものは既存の名前を変えない。市場・業種は、マスタに
  あるものはマスタで更新し、マスタに無い銘柄（東証以外・
  上場直後など）は相場表由来マスタ（quotation_master）で
  埋める。市場間の優先は
  東証＞名証＞福証＞札証で、銘柄名は略称で上書きしない。相場表
  由来の業種は INDUSTRY_ALIASES で正式名へ寄せる（取り込み時
  反映・新規登録の解決と揃え、別名表記へ戻さない）。業種が
  無いカテゴリでは既存の業種を消さない。J-Quantsの業種「その他」
  は空扱いとし、相場表由来の業種（REIT・ETF等）があればそれを
  優先し、無ければ既存の業種を残す（ADR 036）。
- 配当予想: 日次スナップショットだけに反映する（表示元は
  最新開示の配当予想の入口に一元化し、マスタへは二重保存
  しない、Issue #577）。対象は登録銘柄全体（stocks）。
  日次スナップショットが表示データのマスターデータであり、
  保有・候補・マスタのどれでもない登録銘柄の配当・指標も
  古いままにしないためである。J-Quantsに予想が無い銘柄の
  既存値は消さない。
  配当変化は反映前の最新開示の配当予想と比べて記録する。
  反映する開示より新しい実効日（開示日、未記録なら行の日付）の
  配当が既にある場合は、古い開示で上書きも変化記録もしない
  （移行で入れた新しい開示の値や開示日未記録の表示値を、
  12週間遅延の古い開示で消さないため。指標の反映は行う）。
- 日次スナップショット: 対象銘柄の最新行に配当予想・配当
  利回りと、PER（直近終値÷予想EPS）・予想EPSの開示日
  （per_disc_date）を反映する。PERの更新は配当予想の有無と
  切り離し、最新予想で計算できない場合（予想EPSが未開示・
  無い・0以下）は古い値を残さずNULLにする（Issue #948）。
  会社予想自体が無い銘柄は開示日に印の日付を入れて空欄を
  確定させる。価格
  入力は current_prices（終値のある直近行、Issue #581）。スナップ
  ショット行が無い銘柄は開示日の行を作って配当予想を残す。
  PBR・自己資本比率・時価総額・ROEは、配当予想の有無にかかわらず
  EDINET財務系列の直近年度と最新終値から一般的な定義で計算して
  反映し（edinet_indicators、#585。J-Quants依存は予想系だけ）、
  根拠開示日（使った年度の提出日）も項目ごとに保持する。計算
  できない項目はNULLへ上書きし、古い値を引き継がない。
"""
from app.config import INDUSTRY_ALIASES
from app.core.current_indicators import NO_FORECAST_PER_DISC_DATE
from app.core.dividend_forecast import latest_dividend
from app.jquants_fins import forecast_inputs, latest_forecast
from app.edinet_indicators import latest_indicators
from app.edinet_issuer_store import sync_issuer_targets
from app.jquants_master import industry_label, list_latest_master, market_label
from app.quotations.labels import (
    QUOTATION_MARKET_PRIORITY,
    quotation_market_label,
)
from app.stock_resolve import edinet_formal_name


def _quotation_master_by_code(main_conn):
    """相場表由来マスタを市場間優先で1銘柄1行に絞って返す。"""
    best = {}
    for row in main_conn.execute(
            "SELECT code, market, segment, industry"
            " FROM quotation_master").fetchall():
        current = best.get(row["code"])
        if current is None \
                or QUOTATION_MARKET_PRIORITY[row["market"]] \
                < QUOTATION_MARKET_PRIORITY[current["market"]]:
            best[row["code"]] = row
    return best


def _quotation_industry(quotation):
    """相場表由来の業種を正式名へ寄せて返す。無ければ None。

    業種は INDUSTRY_ALIASES で正式名へ寄せる（取り込み時反映と
    揃える）。業種の前後空白は除去し、空文字・空白のみの業種は
    業種が無いものとして扱う。
    """
    if quotation is None:
        return None
    industry = (quotation["industry"] or "").strip() or None
    if industry is not None:
        industry = INDUSTRY_ALIASES.get(industry, industry)
    return industry


def _apply_quotation_master(main_conn, stock, quotation):
    """J-Quantsマスタに無い銘柄の市場・業種を相場表由来で埋める。

    業種が無いカテゴリでは既存の業種を消さない。
    """
    market = quotation_market_label(
        quotation["market"], quotation["segment"])
    industry = _quotation_industry(quotation)
    main_conn.execute(
        "UPDATE stocks SET market = %s,"
        " industry = COALESCE(%s, industry)"
        " WHERE code = %s",
        (market, industry, stock["code"]))


def _apply_master(main_conn, analysis_conn, master_by_code):
    """銘柄名・市場・業種を反映し、更新した銘柄数を返す。"""
    updated = 0
    quotation_by_code = _quotation_master_by_code(main_conn)
    stocks = main_conn.execute(
        "SELECT code, industry FROM stocks").fetchall()
    for stock in stocks:
        master = master_by_code.get(stock["code"])
        if master is None:
            changed = False
            quotation = quotation_by_code.get(stock["code"])
            if quotation is not None:
                _apply_quotation_master(main_conn, stock, quotation)
                changed = True
            # 名前はEDINET正式名を正とする（#631）。マスタにも
            # 無い銘柄は引けない場合に既存の名前を変えない
            name = edinet_formal_name(analysis_conn, stock["code"])
            if name is not None:
                main_conn.execute(
                    "UPDATE stocks SET name = %s WHERE code = %s",
                    (name, stock["code"]))
                changed = True
            if changed:
                updated += 1
            continue
        industry = industry_label(master)
        if industry == "その他":
            # 「その他」は空扱い。相場表由来の業種（ETF等）を優先し、
            # 無ければ既存業種（REIT等）を残す。既存も空欄・「その他」
            # なら業種は変えない（ADR 036）
            quotation_industry = _quotation_industry(
                quotation_by_code.get(stock["code"]))
            if quotation_industry is not None:
                industry = quotation_industry
            elif stock["industry"] and stock["industry"] != "その他":
                industry = stock["industry"]
            else:
                industry = None
        # 名前はEDINET正式名を正とし、引けない銘柄だけ
        # 12週間遅延のマスタ名で補う（#631）
        name = edinet_formal_name(analysis_conn, stock["code"]) \
            or master["name"]
        main_conn.execute(
            "UPDATE stocks SET name = %s, market = %s,"
            " industry = COALESCE(%s, industry) WHERE code = %s",
            (name, market_label(master), industry, stock["code"]))
        updated += 1
    return updated


def _record_change(main_conn, run_id, code, old, new):
    if old is not None and float(old) != float(new):
        main_conn.execute(
            "INSERT INTO dividend_changes(run_id, code, old_div, new_div)"
            " VALUES (%s, %s, %s, %s)", (run_id, code, old, new))


def _apply_snapshot(main_conn, analysis_conn, code, dividend,
                    disc_date, eps, per_disc_date):
    """最新行へ配当予想（ある場合）と指標・PERを反映する。

    指標とPERは配当予想の有無にかかわらず毎回反映し、計算
    できない項目はNULLへ上書きする。PERの根拠開示日は予想EPS
    の開示日（per_disc_date）で、配当予想の開示日とは別に
    保持する。価格入力は current_prices（終値のある直近行）
    で、最新行の終値がNULLでも直近終値で計算する（#581）。
    配当予想が無い場合は配当まわりの列には触らない（既存値を
    消さない）。スナップショット行が無い銘柄は、配当予想か
    PERの開示日がある場合だけ開示日の行を作って残す（終値が
    無いため現在値には影響しない）。
    """
    snap = main_conn.execute(
        "SELECT snap_date"
        " FROM daily_snapshots WHERE code = %s"
        " ORDER BY snap_date DESC LIMIT 1", (code,)).fetchone()
    if snap is None:
        if dividend is not None or per_disc_date is not None:
            main_conn.execute(
                "INSERT INTO daily_snapshots(code, snap_date,"
                " dividend_forecast, dividend_disc_date,"
                " per_disc_date)"
                " VALUES (%s, COALESCE(%s, %s, CURRENT_DATE),"
                " %s, %s, %s)"
                " ON CONFLICT (code, snap_date) DO UPDATE SET"
                " dividend_forecast = EXCLUDED.dividend_forecast,"
                " dividend_disc_date = EXCLUDED.dividend_disc_date,"
                " per_disc_date = EXCLUDED.per_disc_date",
                (code, disc_date, per_disc_date, dividend, disc_date,
                 per_disc_date))
        return
    current = main_conn.execute(
        "SELECT price FROM current_prices WHERE code = %s",
        (code,)).fetchone()
    price = current["price"] if current is not None else None
    indicators = latest_indicators(analysis_conn, code, price)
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
    close = float(price) if price else None
    per = close / eps if close and eps and eps > 0 else None
    sets += ", per = %s, per_disc_date = %s"
    params += [per, per_disc_date or NO_FORECAST_PER_DISC_DATE]
    if dividend is not None:
        yield_pct = dividend / close * 100 if close else None
        sets += (", dividend_forecast = %s, dividend_yield = %s,"
                 " dividend_disc_date = %s")
        params += [dividend, yield_pct, disc_date]
    main_conn.execute(
        f"UPDATE daily_snapshots SET {sets}"
        " WHERE code = %s AND snap_date = %s",
        (*params, code, snap["snap_date"]))


def apply_jquants_updates(main_conn, analysis_conn, *, run_id=None,
                          progress=None):
    """J-Quants蓄積分を反映し、{ok, ng, first_error} を返す。

    対象は登録銘柄全体（stocks。日次スナップショットが表示
    データのマスターデータのため、保有・候補・マスタのどれでも
    ない登録銘柄も反映する）。銘柄単位の失敗は数えて続け、
    全体は落とさない。あわせて発行者提出書類の蓄積対象を
    登録銘柄へ同期する（Issue #978。新規登録銘柄は翌日の
    同期から対象になる）。
    progress(code) は進捗記録用に銘柄ごとに呼ぶ。
    """
    _apply_master(main_conn, analysis_conn,
                  list_latest_master(analysis_conn))
    targets = [r["code"] for r in main_conn.execute(
        "SELECT code FROM stocks ORDER BY code").fetchall()]
    sync_issuer_targets(analysis_conn, targets)
    analysis_conn.commit()
    ok = ng = 0
    first_error = None
    for code in targets:
        try:
            row = latest_forecast(analysis_conn, code)
            inputs = forecast_inputs(row) if row is not None else None
            dividend = inputs["dividend_annual"] if inputs else None
            disc_date = eps = per_disc_date = None
            if inputs is not None:
                # PERは配当予想の有無と切り離し、予想EPSとその
                # 開示日（業績予想の開示日）で更新する（#948）。
                per_disc_date = inputs["disc_date"]
                eps = inputs["eps"]
                eps = float(eps) if eps is not None else None
            if dividend is not None:
                dividend = float(dividend)
                disc_date = inputs["dividend_disc_date"]
                # 配当変化は反映前の最新開示の配当予想と比べる。
                # 最新行の配当列が空でも取りこぼさない。反映する
                # 開示より新しい実効日の値が既にある場合は、古い
                # 開示で上書きも変化記録もしない。
                before = latest_dividend(main_conn, code)
                if (before is not None and disc_date is not None
                        and before["effective_date"] > disc_date):
                    dividend = None
                else:
                    _record_change(
                        main_conn, run_id, code,
                        before["value"] if before is not None else None,
                        dividend)
            _apply_snapshot(
                main_conn, analysis_conn, code, dividend, disc_date,
                eps, per_disc_date)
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
