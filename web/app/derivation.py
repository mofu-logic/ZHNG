"""Issue #128: 保有イベント列から保有を導出する再計算。

derive_state は1キー分のイベント dict 列から現在の
(株数, 平均取得単価) を導出する純粋関数。
rebuild_holdings は新モデルイベントを持つキーだけ holdings を再構築する。
"""
import math
from decimal import Decimal

_CORRECTION_KINDS = {"correction", "baseline_correction"}
_MERGE_FIELDS = (
    "event_date",
    "delta_shares",
    "price",
    "abs_shares",
    "abs_avg_price",
    "ratio",
)


def _dec(value):
    if value is None or isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def derive_state(events):
    events = list(events)
    voided_ids = {e.get("id") for e in events if e.get("voided_at") is not None}

    # 対象を指す訂正のうち最新の id だけが、項目ごとに置き換える。
    latest_correction = {}
    for e in events:
        if e.get("kind") not in _CORRECTION_KINDS:
            continue
        if e.get("voided_at") is not None:
            continue
        target = e.get("corrects_event_id")
        if target is None or target in voided_ids:
            continue
        prev = latest_correction.get(target)
        if prev is None or (e.get("id") or 0) > (prev.get("id") or 0):
            latest_correction[target] = e

    effective = []
    for e in events:
        if e.get("voided_at") is not None:
            continue
        if e.get("kind") in _CORRECTION_KINDS:
            continue
        merged = dict(e)
        corr = latest_correction.get(e.get("id"))
        if corr is not None:
            for field in _MERGE_FIELDS:
                if corr.get(field) is not None:
                    merged[field] = corr.get(field)
            if corr.get("not_in_baseline"):
                merged["not_in_baseline"] = True
        effective.append(merged)

    baseline_dates = sorted(
        {e["event_date"] for e in effective
         if e.get("kind") == "baseline" and e.get("event_date") is not None}
    )

    def defer_target(event):
        """not_in_baseline の差分が効く基点日（発生日以降で最初の基点）。

        基点が無ければ None（発生日にそのまま効く）。
        """
        on = event.get("event_date")
        if on is None:
            return None
        for d in baseline_dates:
            if d >= on:
                return d
        return None

    shares = 0
    avg = None

    def apply_delta(e):
        nonlocal shares, avg
        delta = e.get("delta_shares")
        if not delta:
            return
        price = _dec(e.get("price"))
        if delta > 0 and price is not None:
            if shares == 0:
                shares = delta
                avg = price
            else:
                total = Decimal(shares) * avg if avg is not None else Decimal(0)
                new_shares = shares + delta
                if new_shares == 0:
                    shares, avg = 0, None
                else:
                    avg = (total + Decimal(delta) * price) / Decimal(new_shares)
                    shares = new_shares
        elif delta > 0:
            shares = shares + delta
        else:
            new_shares = shares + delta
            if new_shares == 0:
                shares, avg = 0, None
            else:
                shares = new_shares

    def apply_ratio(e):
        nonlocal shares, avg
        ratio = _dec(e.get("ratio"))
        if ratio is None or shares == 0:
            return
        new_shares = math.floor(Decimal(shares) * ratio)
        if new_shares == 0:
            shares, avg = 0, None
        else:
            shares = new_shares
            if avg is not None:
                avg = avg / ratio

    by_date = {}
    for e in effective:
        if e.get("event_date") is not None:
            by_date.setdefault(e["event_date"], []).append(e)

    for on in sorted(by_date):
        day = by_date[on]
        baselines = [e for e in day if e.get("kind") == "baseline"]
        if baselines:
            base = max(baselines, key=lambda e: e.get("id") or 0)
            base_shares = base.get("abs_shares") or 0
            shares = base_shares
            avg = _dec(base.get("abs_avg_price")) if base_shares != 0 else None
            # この基点へ保留されていた印つき差分と、同日の印つき差分が
            # 基点の直後に効く。
            pending = []
            for e in effective:
                if e.get("kind") == "baseline" or e.get("kind") == "ratio":
                    continue
                if e.get("delta_shares") is None:
                    continue
                if not e.get("not_in_baseline"):
                    continue
                if e.get("event_date") is None or e["event_date"] > on:
                    continue
                if defer_target(e) == on:
                    pending.append(e)
            for e in sorted(pending, key=lambda e: (e["event_date"], e.get("id") or 0)):
                apply_delta(e)
            continue
        # 比率は同日の差分より先に適用する（変換後の単位で差分が効く）。
        for e in sorted((e for e in day if e.get("kind") == "ratio"),
                        key=lambda e: e.get("id") or 0):
            apply_ratio(e)
        for e in sorted(day, key=lambda e: e.get("id") or 0):
            if e.get("kind") == "ratio" or e.get("delta_shares") is None:
                continue
            if e.get("not_in_baseline"):
                target = defer_target(e)
                if target is not None and target > on:
                    continue  # 後ろの基点の直後まで保留する
            apply_delta(e)

    if shares == 0:
        avg = None
    return (shares, avg)


_EVENT_COLUMNS = (
    "id, kind, event_date, delta_shares, price, abs_shares,"
    " abs_avg_price, ratio, corrects_event_id, voided_at, not_in_baseline"
)


def _row_to_event(row):
    if isinstance(row, dict):
        return dict(row)
    keys = [c.strip() for c in _EVENT_COLUMNS.split(",")]
    return dict(zip(keys, row))


def rebuild_holdings(conn):
    """新モデルイベント（event_date が NULL でないもの）を持つキーだけ
    holdings を導出結果に合わせて再構築する。"""
    key_rows = conn.execute(
        "SELECT DISTINCT code, account_type, broker FROM holding_events"
        " WHERE event_date IS NOT NULL"
    ).fetchall()
    keys = []
    for row in key_rows:
        if isinstance(row, dict):
            keys.append((row["code"], row["account_type"], row["broker"]))
        else:
            keys.append((row[0], row[1], row[2]))
    for code, account_type, broker in keys:
        rows = conn.execute(
            f"SELECT {_EVENT_COLUMNS} FROM holding_events"
            " WHERE code = %s AND account_type = %s"
            " AND broker IS NOT DISTINCT FROM %s ORDER BY id",
            (code, account_type, broker),
        ).fetchall()
        shares, avg = derive_state([_row_to_event(r) for r in rows])
        if shares == 0:
            conn.execute(
                "DELETE FROM holdings WHERE code = %s"
                " AND account_type = %s AND broker IS NOT DISTINCT FROM %s",
                (code, account_type, broker),
            )
        else:
            cur = conn.execute(
                "UPDATE holdings SET avg_price = %s, shares = %s"
                " WHERE code = %s AND account_type = %s"
                " AND broker IS NOT DISTINCT FROM %s",
                (avg, shares, code, account_type, broker),
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO holdings(code, account_type, broker,"
                    " avg_price, shares) VALUES (%s, %s, %s, %s, %s)",
                    (code, account_type, broker, avg, shares),
                )
