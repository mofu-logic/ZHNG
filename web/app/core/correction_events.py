"""訂正の有効イベントの組み立て。

core/corrections.py から切り出した（Issue #441）。取引の delta
イベントへ最新の訂正をマージした有効イベントの組み立てと、
legacy 変換のシミュレーション（書き込まずに変換後のイベント列を
作る）と訂正ダイアログの初期値を置く。関数は接続済みの conn を受け取り、呼び出し側が
コミットする。
"""

from datetime import timedelta

from app.core.legacy_linkage import (
    _converted_event_plan,
    _legacy_linkage_event,
)
from app.core.linkage import (
    _KEY_WHERE,
    _trade_delta_events,
)


_CORRECTION_MERGE_FIELDS = (
    "event_date", "delta_shares", "price", "abs_shares",
    "abs_avg_price", "ratio",
)


def _executed_total(events):
    """The events' total executed shares (absolute deltas)."""
    return sum(abs(e["delta_shares"] or 0) for e in events)


def _effective_trade_events(conn, source_type, source_id):
    """A trade's delta events with each event's latest correction
    merged in (the derivation's merge, per event). Voided events
    and correction events themselves are not delta events."""
    rows = _trade_delta_events(conn, source_type, source_id)
    events = [
        dict(r) for r in rows
        if r["voided_at"] is None
        and r["kind"] not in ("correction", "baseline_correction")
        and r["corrects_event_id"] is None
    ]
    if not events:
        return []
    ids = [e["id"] for e in events]
    corrections = conn.execute(
        "SELECT * FROM holding_events WHERE corrects_event_id = ANY(%s)"
        " AND kind IN ('correction', 'baseline_correction')"
        " AND voided_at IS NULL ORDER BY id",
        (ids,),
    ).fetchall()
    return _merge_corrections(events, corrections)


def _merge_corrections(events, corrections):
    """Merge each event's latest correction into it (the
    derivation's merge, per event), corrections in id order."""
    latest = {}
    for corr in sorted(corrections, key=lambda c: c.get("id") or 0):
        latest[corr["corrects_event_id"]] = dict(corr)
    effective = []
    for event in events:
        merged = dict(event)
        corr = latest.get(event["id"])
        if corr is not None:
            for field in _CORRECTION_MERGE_FIELDS:
                if corr.get(field) is not None:
                    merged[field] = corr[field]
            if corr.get("not_in_baseline"):
                merged["not_in_baseline"] = True
        effective.append(merged)
    return effective


def _effective_events_from_list(events, source_type, source_id):
    """_effective_trade_events over an in-memory event list (the
    simulated legacy conversion below): a trade's delta events
    from the list, with corrections from the same list merged."""
    delta = [
        dict(e) for e in events
        if e.get("source_type") == source_type
        and e.get("source_id") == source_id
        and e.get("voided_at") is None
        and e.get("kind") not in ("correction", "baseline_correction")
        and e.get("corrects_event_id") is None
        and e.get("event_date") is not None
        and e.get("delta_shares") is not None
    ]
    delta.sort(key=lambda e: e.get("id") or 0)
    if not delta:
        return []
    ids = {e["id"] for e in delta}
    corrections = [
        e for e in events
        if e.get("kind") in ("correction", "baseline_correction")
        and e.get("voided_at") is None
        and e.get("corrects_event_id") in ids
    ]
    return _merge_corrections(delta, corrections)


def _simulated_converted_key_events(conn, key):
    """The key's event list as _convert_legacy_key would leave it,
    built in memory only (nothing is written): legacy events are
    rewritten by their conversion plan, legacy reversals void
    their targets and drop out, and a legacy chain that starts
    from a non-empty holding gains the same starting baseline the
    conversion inserts. New-model events pass through unchanged.
    Used so a preview (and the history dialog defaults) can treat
    a legacy-only trade exactly as the apply path will after the
    real conversion, without changing any state."""
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM holding_events"
        f" WHERE {_KEY_WHERE} ORDER BY id",
        key).fetchall()]
    legacy = [e for e in rows if e.get("event_date") is None]
    if not legacy:
        return [e for e in rows if e.get("event_date") is not None]
    plans = {e["id"]: _converted_event_plan(conn, e) for e in legacy}
    converted = [e for e in rows if e.get("event_date") is not None]
    first = legacy[0]
    if first["shares_before"]:
        converted.append({
            "id": min(e["id"] for e in rows) - 1,
            "code": key[0], "account_type": key[1], "broker": key[2],
            "kind": "baseline", "source_type": "manual",
            "source_id": None,
            "event_date": plans[first["id"]][0] - timedelta(days=1),
            "delta_shares": None, "price": None,
            "abs_shares": first["shares_before"],
            "abs_avg_price": first["avg_price_before"],
            "corrects_event_id": None, "voided_at": None,
            "not_in_baseline": False,
        })
    void_ids = set()
    for event in legacy:
        if event["reverses_event_id"] is not None:
            void_ids.add(event["reverses_event_id"])
            continue
        event_date, price, as_baseline = plans[event["id"]]
        merged = dict(event)
        if as_baseline:
            merged.update(
                kind="baseline", event_date=event_date,
                delta_shares=None, price=None,
                abs_shares=event["shares_after"],
                abs_avg_price=event["avg_price_after"])
        else:
            merged.update(event_date=event_date, price=price)
        converted.append(merged)
    for event in converted:
        if event.get("id") in void_ids and event.get("voided_at") is None:
            event["voided_at"] = "simulated-void"
    converted.sort(key=lambda e: e.get("id") or 0)
    return converted


def correction_dialog_defaults(conn, *, source_type, source_id, kind,
                               row):
    """The correction dialog's initial values for one history row,
    or None when the row cannot be corrected (unlinked, cancelled,
    or no delta events -- a legacy-only trade counts through the
    simulated conversion, as its preview/apply do). The date and
    price are the primary (first delta) event's effective values;
    the shares are the trade's effective executed total."""
    if row["account_type"] is None or row["cancelled_at"] is not None:
        return None
    events = _effective_trade_events(conn, source_type, source_id)
    if not events:
        legacy = _legacy_linkage_event(conn, source_type, source_id, kind)
        if legacy is None:
            return None
        key = (legacy["code"], legacy["account_type"], legacy["broker"])
        events = _effective_events_from_list(
            _simulated_converted_key_events(conn, key),
            source_type, source_id)
        if not events:
            return None
    if _executed_total(events) == 0:
        return None
    primary = events[0]
    price = primary["price"]
    if price is None:
        price = row["avg_price"] if kind == "buy" else row["sell_price"]
    return {
        "executed_date": primary["event_date"],
        "executed_shares": _executed_total(events),
        "price": price,
    }
