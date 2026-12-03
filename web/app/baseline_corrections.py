"""保有状態の訂正のサービス層。

corrections.py から baseline correction 節（Issue #170）を
切り出したモジュール（Issue #199）。振る舞いは変えない
（純粋な移動）。

関数は接続済みの conn を受け取り、呼び出し側がコミットする。
"""

from decimal import Decimal

from app.core.derivation import (
    derive_state,
)
from app.core.derivation_trace import (
    _delete_preview_dict,
)
from app.core.linkage import (
    _key_events,
    _rebuild_key,
)


# ------------------------------------------------ baseline correction (170)
# Issue #170: a baseline (利用者向け呼称は「保有状態」) is corrected
# by posting a baseline_correction against the original baseline
# event, never by rewriting it. The derivation merges only the
# latest correction per target, so repeated corrections through
# the same original baseline id work and the latest wins. An
# inconsistent derived result does not block the correction.

def _baseline_event_or_none(conn, event_id):
    row = conn.execute(
        "SELECT * FROM holding_events WHERE id = %s", (event_id,)
    ).fetchone()
    if row is None or row["kind"] != "baseline" \
            or row["voided_at"] is not None:
        return None
    return row


def _effective_baseline_dates(events):
    latest = {}
    for e in events:
        if e.get("kind") in ("correction", "baseline_correction") \
                and e.get("voided_at") is None \
                and e.get("corrects_event_id") is not None:
            prev = latest.get(e["corrects_event_id"])
            if prev is None or (e.get("id") or 0) > (prev.get("id") or 0):
                latest[e["corrects_event_id"]] = e
    dates = []
    departure_by_id = {}
    for e in events:
        if e.get("kind") != "baseline" or e.get("voided_at") is not None:
            continue
        corr = latest.get(e.get("id"))
        d = e.get("event_date")
        if corr is not None and corr.get("event_date") is not None:
            d = corr["event_date"]
        departure_by_id[e.get("id")] = d
        if d is not None:
            dates.append(d)
    return sorted(set(dates)), departure_by_id


def preview_baseline_correction(conn, event_id, *, event_date,
                                abs_shares, abs_avg_price):
    """Preview a baseline correction. Returns ('not_found', None)
    or ('ok', preview dict); nothing changes."""
    row = _baseline_event_or_none(conn, event_id)
    if row is None:
        return "not_found", None
    key = (row["code"], row["account_type"], row["broker"])
    events = _key_events(conn, *key)
    shares_before, avg_before = derive_state(events)
    synthetic = {
        "id": max((e.get("id") or 0 for e in events), default=0) + 1,
        "kind": "baseline_correction",
        "corrects_event_id": event_id,
        "event_date": event_date,
        "delta_shares": None,
        "price": None,
        "abs_shares": abs_shares,
        "abs_avg_price": Decimal(str(abs_avg_price)),
        "ratio": None,
        "voided_at": None,
        "not_in_baseline": False,
    }
    shares_after, avg_after = derive_state(events + [synthetic])
    baseline_dates, departure_by_id = _effective_baseline_dates(events)
    departure = departure_by_id.get(event_id, row["event_date"])
    crosses = None
    if departure is not None and departure != event_date:
        # Crossed baselines lie between the departure and arrival
        # dates, including the arrival date but not the departure.
        lo = min(departure, event_date)
        hi = max(departure, event_date)
        crossed = [d for d in baseline_dates
                   if lo <= d <= hi and d != departure]
        if crossed:
            crosses = min(crossed)
    return "ok", {
        **_delete_preview_dict(
            (shares_before, avg_before), (shares_after, avg_after)),
        "crosses_baseline_on": crosses,
    }


def apply_baseline_correction(conn, event_id, *, event_date,
                              abs_shares, abs_avg_price):
    """Apply a baseline correction. Returns 'not_found' or 'ok'."""
    row = _baseline_event_or_none(conn, event_id)
    if row is None:
        return "not_found"
    key = (row["code"], row["account_type"], row["broker"])
    conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, abs_shares,"
        " abs_avg_price, corrects_event_id)"
        " VALUES (%s,%s,%s,'baseline_correction','manual',NULL,%s,%s,%s,%s)",
        (key[0], key[1], key[2], event_date, abs_shares,
         Decimal(str(abs_avg_price)), event_id),
    )
    _rebuild_key(conn, *key)
    return "ok"
