"""サマリー画面「資産の推移」のデータ組み立て（Issue #980）。

株式と投資信託を1つのグラフに積み上げる。現金・年金資産は
逐次保存していないため入れない。

- 株式評価額は日次スナップショット（daily_snapshots）の終値と
  保有イベントから日ごとに再構成する。価格の記録がある日以降
  だけを出し、現在の保有を過去価格に当てた試算は出さない。
  売買で株数が変わる日は、その日の保有で評価する。価格が無い
  銘柄は評価額に含めない（業種別比率と同じ扱い）。
- 投資信託は日次記録（investment_trust_daily_records）を始めた
  日以降だけ出す。記録が無い期間を現在の値で埋めない。
- 合計取得額は株式（平均取得単価×株数）と投資信託（平均取得額
  から求めた合計）の和。買付・売却・その他の取得と、投資信託の
  取得額の増減（積立・解約）がある日に段差マーカー（◆）を付ける。
- 期間統計は株式と投資信託の両方がある範囲で計算する。投資信託
  の記録開始による見かけの増加を期間中の増減に混ぜないため。
  増減の表示名は「期間中の増減（売買含む）」とし、運用成果と
  誤認させない。

期間の絞り込みと期間統計はサーバ側で計算する（ADR 008）。期間
タブは株価推移（Issue #74）と同じ並びで、初期表示は3か月。
選んだ期間は Cookie（period_asset-history）に保存し、初期描画は
サーバが Cookie を読む。URL明示指定（?period=）が保存値より
優先する（フィルタ保持 Issue #910 と同じ方式）。
"""
from bisect import bisect_right

from app.config import INDUSTRY_PALETTE
from app.core.derivation_trace import derive_trace
from app.core.price_history import PERIODS, period_start
from app.services import list_holding_events

__all__ = [
    "COOKIE_NAME",
    "DEFAULT_PERIOD",
    "PERIODS",
    "build_asset_history",
    "load_asset_history",
    "resolve_period",
]

DEFAULT_PERIOD = "3m"
COOKIE_NAME = "period_asset-history"
_PERIOD_KEYS = {key for key, _label, _months in PERIODS}

# これを超える日付の空白では線を切る（株価推移と同じ物差し）。
_GAP_BREAK_DAYS = 10

_EVENT_LABELS = {
    "buy": "買付",
    "sell": "売却",
    "other_acquisition": "その他の取得",
}


def resolve_period(query_value, cookie_value):
    """初期表示の期間。URL明示指定を Cookie の保存値より優先し、
    不正な値は保存なしとして扱う。"""
    if query_value in _PERIOD_KEYS:
        return query_value
    if cookie_value in _PERIOD_KEYS:
        return cookie_value
    return DEFAULT_PERIOD


def _as_of(rows, days):
    """rows（date 昇順の dict 列）を days ごとの直近値へ展開する。

    最初の記録より前の日は None（記録が無いことを 0 と混ぜない）。
    """
    dates = [row["date"] for row in rows]
    result = []
    for day in days:
        index = bisect_right(dates, day) - 1
        result.append(rows[index] if index >= 0 else None)
    return result


def _stats(rows):
    """両方がある範囲の期間統計。rows は日ごとの dict 列。"""
    complete = [row for row in rows
                if row["stock"] is not None
                and row["fund"] is not None]
    if not complete:
        return {"from": None, "to": None, "first_value": None,
                "current_value": None, "change": None,
                "profit": None, "profit_rate": None}
    first, last = complete[0], complete[-1]
    profit = last["total"] - last["acquisition"]
    return {
        "from": first["date"].isoformat(),
        "to": last["date"].isoformat(),
        "first_value": first["total"],
        "current_value": last["total"],
        "change": last["total"] - first["total"],
        "profit": profit,
        "profit_rate": (profit / last["acquisition"] * 100
                        if last["acquisition"] else None),
    }


def build_asset_history(stock_daily, fund_records, trade_events,
                        period):
    """積み上げ系列と期間統計を返す純粋関数。

    stock_daily は {date, value, acquisition} の昇順列（価格の
    記録がある日だけ）。fund_records は同じ形の日次記録列で、
    空列は「投資信託が無い」こと、None は「保有はあるが記録が
    まだ無い」ことを表す。trade_events は {date, label, amount}。
    """
    stock_daily = sorted(stock_daily, key=lambda row: row["date"])
    fund_known = fund_records is not None
    fund_records = sorted(fund_records or [],
                          key=lambda row: row["date"])
    axis = sorted({row["date"] for row in stock_daily}
                  | {row["date"] for row in fund_records})
    if not axis:
        return {
            "period": period, "dates": [], "stock_values": [],
            "fund_values": [], "total_values": [],
            "acquisition_values": [], "markers": [], "events": [],
            "stats": _stats([]), "palette": list(INDUSTRY_PALETTE),
        }
    latest = axis[-1]
    start = period_start(latest, period)
    # 売買の日は軸に含め、段差がその日に出るようにする。記録の
    # 範囲外（開始前・最新日より後）の売買は軸を広げない。
    event_days = {event["date"] for event in trade_events
                  if axis[0] <= event["date"] <= latest}
    days = sorted(set(axis) | event_days)
    if start is not None:
        days = [day for day in days if day >= start]
    stock_rows = _as_of(stock_daily, days)
    fund_rows = _as_of(fund_records, days)

    rows = []
    previous_fund_acquisition = None
    for day, stock, fund in zip(days, stock_rows, fund_rows):
        if not fund_known:
            fund_value = fund_acquisition = None
        elif fund is None and not fund_records:
            # 投資信託が無い場合は 0 として両方ある範囲に含める
            fund_value = fund_acquisition = 0
        elif fund is None:
            fund_value = fund_acquisition = None
        else:
            fund_value = fund["value"]
            fund_acquisition = fund["acquisition"]
        stock_value = stock["value"] if stock else None
        stock_acquisition = stock["acquisition"] if stock else None
        total = None
        acquisition = None
        if stock_value is not None or fund_value is not None:
            total = (stock_value or 0) + (fund_value or 0)
            acquisition = ((stock_acquisition or 0)
                           + (fund_acquisition or 0))
        # 同じ日の同じ種類の出来事は合計して1行にする
        # （保有状態の記録開始が同日に多数ある場合など）。
        day_events = []
        by_label = {}
        for event in trade_events:
            if event["date"] != day or \
                    (start is not None and event["date"] < start):
                continue
            existing = by_label.get(event["label"])
            if existing is None:
                existing = {"label": event["label"],
                            "amount": event["amount"]}
                by_label[event["label"]] = existing
                day_events.append(existing)
            elif event["amount"] is not None:
                existing["amount"] = (
                    (existing["amount"] or 0) + event["amount"])
        if (fund_acquisition is not None
                and previous_fund_acquisition is not None
                and fund_acquisition != previous_fund_acquisition):
            diff = fund_acquisition - previous_fund_acquisition
            day_events.append({
                "label": "積立" if diff > 0 else "解約",
                "amount": abs(diff),
            })
        if fund_acquisition is not None:
            previous_fund_acquisition = fund_acquisition
        rows.append({
            "date": day, "stock": stock_value, "fund": fund_value,
            "total": total, "acquisition": acquisition,
            "events": day_events,
        })

    # 保有状態の記録が始まる前の、合計が0の日は出さない
    # （資産が無かった期間として誤認させないため）。期間の
    # 途中や末尾の0はそのまま出す。
    while rows and not rows[0]["total"]:
        # ただし全期間0の場合は最後の1日を残す
        if len(rows) == 1:
            break
        rows.pop(0)

    dates, stock_values, fund_values = [], [], []
    total_values, acquisition_values, markers, events = [], [], [], []
    previous_day = None
    for row in rows:
        if (previous_day is not None
                and (row["date"] - previous_day).days
                > _GAP_BREAK_DAYS):
            dates.append("")
            stock_values.append(None)
            fund_values.append(None)
            total_values.append(None)
            acquisition_values.append(None)
            markers.append(False)
            events.append([])
        previous_day = row["date"]
        dates.append(row["date"].isoformat())
        stock_values.append(row["stock"])
        fund_values.append(row["fund"])
        total_values.append(row["total"])
        acquisition_values.append(row["acquisition"])
        markers.append(bool(row["events"]))
        events.append(row["events"])
    return {
        "period": period,
        "dates": dates,
        "stock_values": stock_values,
        "fund_values": fund_values,
        "total_values": total_values,
        "acquisition_values": acquisition_values,
        "markers": markers,
        "events": events,
        "stats": _stats(rows),
        "palette": list(INDUSTRY_PALETTE),
    }


def _key_steps_and_events(conn, code, account_type, broker):
    """1キー分の (発生日, 株数, 平均取得単価) の段と売買イベント。

    訂正で発生日が置き換わったイベントは、訂正後の日を切り替わる
    時点とする（株価推移の平均取得単価の線と同じ扱い）。
    """
    events = [dict(row) for row in list_holding_events(
        conn, code, account_type, broker)]
    corrected_days = {}
    corrections = {}
    for event in events:
        if event.get("kind") in ("correction",
                                 "baseline_correction") \
                and event.get("voided_at") is None:
            target = event.get("corrects_event_id")
            if event.get("event_date") is not None:
                corrected_days[target] = event["event_date"]
            # 訂正後の株数・単価で売買金額を出す（最新の訂正だけ）
            if target not in corrections or \
                    (event.get("id") or 0) > \
                    (corrections[target].get("id") or 0):
                corrections[target] = event
    steps = []
    trades = []
    previous_state = None
    for row in derive_trace(events):
        state = row["state"]
        event = row["event"]
        day = corrected_days.get(event.get("id"),
                                 event.get("event_date"))
        if state is None or day is None:
            continue
        steps.append((day, state[0], state[1]))
        label = _EVENT_LABELS.get(event.get("kind"))
        if label is not None:
            correction = corrections.get(event.get("id"), {})
            delta = correction.get("delta_shares")
            if delta is None:
                delta = event.get("delta_shares")
            price = correction.get("price")
            if price is None:
                price = event.get("price")
            if delta:
                amount = (abs(float(delta) * float(price))
                          if price is not None else None)
                trades.append({"date": day, "label": label,
                               "amount": amount})
        elif event.get("kind") == "baseline" and (
                previous_state is None and state[0] > 0
                or previous_state is not None
                and state != previous_state):
            # 保有状態の記録開始・訂正で段差が出る日にも◆を
            # 付ける（買付による増加と誤認させないため）。
            def _acquisition(state_):
                return (state_[0] * float(state_[1])
                        if state_[1] is not None else 0.0)
            trades.append({
                "date": day,
                "label": ("保有状態の記録開始"
                          if previous_state is None
                          else "保有状態の訂正"),
                "amount": abs(_acquisition(state) - (
                    _acquisition(previous_state)
                    if previous_state is not None else 0.0)),
            })
        previous_state = state
    steps.sort(key=lambda step: step[0])
    return steps, trades


def _stock_daily(conn, period, fund_latest):
    """株式の日次評価額と取得額、売買イベントを再構成する。"""
    keys = conn.execute(
        "SELECT DISTINCT code, account_type, broker"
        " FROM holding_events WHERE event_date IS NOT NULL"
        " UNION SELECT code, account_type, broker FROM holdings"
    ).fetchall()
    if not keys:
        return [], []
    steps_by_key = {}
    trades = []
    codes = set()
    for key in keys:
        code = key["code"]
        codes.add(code)
        steps, key_trades = _key_steps_and_events(
            conn, code, key["account_type"], key["broker"])
        if not steps:
            # 日付のあるイベントが無い保有は現在の保有を全期間に
            # 当てる（保有状態の記録が無い旧データ。今日の合計を
            # 業種別比率と一致させるため）。
            holding = conn.execute(
                "SELECT shares, avg_price FROM holdings"
                " WHERE code = %s AND account_type = %s"
                " AND broker IS NOT DISTINCT FROM %s",
                (code, key["account_type"], key["broker"]),
            ).fetchone()
            if holding is not None:
                steps = [(None, holding["shares"],
                          holding["avg_price"])]
        steps_by_key[(code, key["account_type"],
                      key["broker"])] = steps
        trades.extend(key_trades)

    # 期間の起点より前の終値は、銘柄ごとに直近1行だけ読んで
    # 持ち越しに使う（表示期間が短いときに全期間を読まない）。
    latest_row = conn.execute(
        "SELECT MAX(snap_date) AS latest FROM daily_snapshots"
        " WHERE code = ANY(%s) AND close_price IS NOT NULL",
        (sorted(codes),),
    ).fetchone()
    latest = latest_row["latest"] if latest_row else None
    if fund_latest is not None and \
            (latest is None or fund_latest > latest):
        latest = fund_latest
    start = period_start(latest, period) if latest else None
    if start is None:
        price_rows = conn.execute(
            "SELECT code, snap_date, close_price FROM daily_snapshots"
            " WHERE code = ANY(%s) AND close_price IS NOT NULL"
            " ORDER BY snap_date",
            (sorted(codes),),
        ).fetchall()
    else:
        price_rows = conn.execute(
            "SELECT code, snap_date, close_price FROM daily_snapshots"
            " WHERE code = ANY(%s) AND close_price IS NOT NULL"
            " AND snap_date >= %s"
            " UNION ALL"
            " SELECT code, snap_date, close_price FROM ("
            "  SELECT DISTINCT ON (code) code, snap_date, close_price"
            "  FROM daily_snapshots"
            "  WHERE code = ANY(%s) AND close_price IS NOT NULL"
            "  AND snap_date < %s"
            "  ORDER BY code, snap_date DESC) carried"
            " ORDER BY snap_date",
            (sorted(codes), start, sorted(codes), start),
        ).fetchall()
    if not price_rows:
        return [], trades
    prices_by_code = {}
    days = sorted({row["snap_date"] for row in price_rows})
    for row in price_rows:
        prices_by_code.setdefault(row["code"], []).append(
            {"date": row["snap_date"],
             "value": float(row["close_price"])})
    price_at = {
        code: _as_of(rows, days)
        for code, rows in prices_by_code.items()
    }

    daily = []
    for index, day in enumerate(days):
        value = 0.0
        acquisition = 0.0
        for (code, _account, _broker), steps in steps_by_key.items():
            shares, avg = 0, None
            for step_day, step_shares, step_avg in steps:
                if step_day is not None and step_day > day:
                    break
                shares, avg = step_shares, step_avg
            if not shares:
                continue
            price_row = price_at.get(code, [None] * len(days))[index]
            if price_row is not None:
                value += shares * price_row["value"]
                # 価格が無い銘柄は評価額にも取得額にも入れない
                # （片方だけ入れると損益が歪むため）。
                if avg is not None:
                    acquisition += shares * float(avg)
        daily.append({"date": day, "value": value,
                      "acquisition": acquisition})
    return daily, trades


def _fund_records(conn):
    rows = conn.execute(
        "SELECT record_date, evaluation_amount_yen,"
        " acquisition_amount_yen FROM investment_trust_daily_records"
        " ORDER BY record_date"
    ).fetchall()
    if rows:
        return [{"date": row["record_date"],
                 "value": row["evaluation_amount_yen"],
                 "acquisition": row["acquisition_amount_yen"]}
                for row in rows]
    has_trusts = conn.execute(
        "SELECT 1 FROM investment_trusts LIMIT 1").fetchone()
    # 保有はあるが記録がまだ無い場合は未記録（None）とし、
    # 0 や現在の値で埋めない。保有が無ければ空列（0として扱う）。
    return None if has_trusts else []


def load_asset_history(conn, period=DEFAULT_PERIOD):
    fund_records = _fund_records(conn)
    fund_latest = (max(row["date"] for row in fund_records)
                   if fund_records else None)
    stock_daily, trades = _stock_daily(conn, period, fund_latest)
    return build_asset_history(
        stock_daily, fund_records, trades, period)
