"""売買の削除プレビューのサービス層。

corrections.py から trade delete previews 節（Issue #136）を
切り出したモジュール（Issue #199）。振る舞いは変えない
（純粋な移動）。

関数は接続済みの conn を受け取り、呼び出し側がコミットする。
削除プレビューは legacy 変換のシミュレーション
（_simulated_converted_key_events）を訂正側と共有するため、
app.core.corrections から import する（依存はこの一方向のみで、
app.core.corrections はこのモジュールを import しない）。
"""

from app.core.corrections import (
    _simulated_converted_key_events,
)
from app.core.derivation import (
    derive_state,
)
from app.core.derivation_trace import (
    _delete_preview_dict,
    _simulated_voided,
)
from app.core.legacy_linkage import (
    _baseline_adjusted_state,
    _legacy_linkage_event,
    _starting_baseline,
)
from app.core.linkage import (
    _has_new_model_events,
    _holding_row_key,
    _holding_state,
    _key_events,
    _trade_delta_events,
)


# ------------------------------------------------ trade delete previews (136)
# Issue #136: the delete confirmation dialog shows what deleting a
# trade would do to the holding, computed exactly as the deletion
# itself would leave it (void the trade's new-model delta events;
# for a legacy-only trade follow _delete_legacy_trade's routes --
# no linkage event: no effect; starting baseline: its correction;
# reversed: no effect; otherwise conversion, then void) but with
# every change simulated in memory, so nothing is written.


def _preview_delete_trade(conn, *, source_type, source_id, kind, row):
    """The derived before/after state of deleting one trade, for
    the trade's single key. Mirrors delete_buy / delete_sale."""
    delta_events = _trade_delta_events(conn, source_type, source_id)
    if delta_events:
        first = delta_events[0]
        key = (first["code"], first["account_type"], first["broker"])
        events = _key_events(conn, *key)
        before = derive_state(events)
        void_ids = {e["id"] for e in delta_events}
        simulated = _simulated_voided(
            events, lambda e: e.get("id") in void_ids)
        return _delete_preview_dict(before, derive_state(simulated))
    event = _legacy_linkage_event(conn, source_type, source_id, kind)
    if event is None:
        # No linkage event (including unlinked trades): the trade
        # never touched holdings, so nothing changes.
        if row["account_type"] is None:
            return _delete_preview_dict((0, None), (0, None))
        key = (row["code"], row["account_type"], row["broker"])
        if _has_new_model_events(conn, *key):
            before = derive_state(_key_events(conn, *key))
        else:
            before = _holding_state(_holding_row_key(conn, *key))
        return _delete_preview_dict(before, before)
    key = (event["code"], event["account_type"], event["broker"])
    events = _key_events(conn, *key)
    baseline = _starting_baseline(events)
    if baseline is not None:
        before = derive_state(events)
        reversed_row = conn.execute(
            "SELECT 1 AS x FROM holding_events"
            " WHERE reverses_event_id = %s LIMIT 1",
            (event["id"],),
        ).fetchone()
        if reversed_row is not None:
            return _delete_preview_dict(before, before)
        new_shares, new_avg = _baseline_adjusted_state(
            events, baseline, event, kind, row)
        synthetic = {
            "id": max((e.get("id") or 0 for e in events), default=0) + 1,
            "kind": "baseline_correction",
            "corrects_event_id": baseline["id"],
            "event_date": baseline["event_date"],
            "delta_shares": None,
            "price": None,
            "abs_shares": new_shares,
            "abs_avg_price": new_avg,
            "ratio": None,
            "voided_at": None,
            "not_in_baseline": False,
        }
        return _delete_preview_dict(
            before, derive_state(events + [synthetic]))
    simulated = _simulated_converted_key_events(conn, key)
    before = derive_state(simulated)
    voided = _simulated_voided(
        simulated,
        lambda e: e.get("source_type") == source_type
        and e.get("source_id") == source_id
        and e.get("delta_shares") is not None
        and e.get("event_date") is not None)
    return _delete_preview_dict(before, derive_state(voided))


def preview_delete_buy(conn, lot_id):
    """Preview deleting a buy lot. Returns ('not_found', None) or
    ('ok', preview dict); nothing changes."""
    row = conn.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()
    if row is None:
        return "not_found", None
    return "ok", _preview_delete_trade(
        conn, source_type="buy_lot", source_id=lot_id, kind="buy",
        row=row)


def preview_delete_sale(conn, sale_id):
    """Preview deleting a sale. Same outcomes as
    preview_delete_buy."""
    row = conn.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()
    if row is None:
        return "not_found", None
    return "ok", _preview_delete_trade(
        conn, source_type="sale", source_id=sale_id, kind="sell",
        row=row)
