"""移管・付け替え・銘柄変更（対で記録する移動系）のサービス層。

stock_events.py から、移管・付け替え・銘柄変更を対のイベント
として記録する関数群を切り出したモジュール（Issue #199）。
振る舞いは変えない（純粋な移動）。

依存は一方向とする：共有ヘルパー（_stock_event_state_before／
_validate_account_type_value／_state_after_incoming）は
stock_events に置き、このモジュールが stock_events を import
する。stock_events はこのモジュールを import しない
（一覧の組み立てで移管対を畳む _fold_transfer_pair は表示用
ヘルパーとして stock_events に残す）。
"""

import uuid
from decimal import Decimal

from app.core.linkage import (
    LinkageError,
    _ensure_starting_baseline,
    _holding_row_key,
    _rebuild_key,
    _validate_broker,
)
from app.core.stock_events import (
    _state_after_incoming,
    _stock_event_state_before,
    _validate_account_type_value,
)


def _insert_transfer_event(conn, *, code, account_type, broker,
                           source_type, event_date, delta_shares,
                           price, before, after, group_id):
    return conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, delta_shares, price,"
        " shares_before, shares_after, avg_price_before,"
        " avg_price_after, event_group_id)"
        " VALUES (%s,%s,%s,'transfer',%s,NULL,%s,%s,%s,%s,%s,%s,%s,%s)"
        " RETURNING *",
        (code, account_type, broker, source_type, event_date,
         delta_shares, price, before[0], after[0], before[1], after[1],
         group_id),
    ).fetchone()


def _record_transfer_pair(conn, *, source_type, event_date,
                          from_key, from_holding, from_delta,
                          from_before, from_after, to_key, to_holding,
                          to_delta, to_price, to_before, to_after):
    """Record one transfer pair: place the starting baselines of
    both keys, insert the outgoing (price NULL) and incoming events
    under one shared event_group_id, and rebuild both keys.
    Returns (group_id, from_row, to_row)."""
    _ensure_starting_baseline(
        conn, code=from_key[0], account_type=from_key[1],
        broker=from_key[2], on_date=event_date, holding=from_holding)
    _ensure_starting_baseline(
        conn, code=to_key[0], account_type=to_key[1],
        broker=to_key[2], on_date=event_date, holding=to_holding)
    group_id = uuid.uuid4().hex
    from_row = _insert_transfer_event(
        conn, code=from_key[0], account_type=from_key[1],
        broker=from_key[2], source_type=source_type,
        event_date=event_date, delta_shares=from_delta, price=None,
        before=from_before, after=from_after, group_id=group_id)
    to_row = _insert_transfer_event(
        conn, code=to_key[0], account_type=to_key[1],
        broker=to_key[2], source_type=source_type,
        event_date=event_date, delta_shares=to_delta, price=to_price,
        before=to_before, after=to_after, group_id=group_id)
    _rebuild_key(conn, *from_key)
    _rebuild_key(conn, *to_key)
    return group_id, from_row, to_row


def _pair_after_states(from_before, to_before, shares, price):
    """(from_after, to_after) for moving `shares` at `price` from
    one key to another: the source keeps its average (moving-average
    method) and the destination averages the incoming price in."""
    from_after_shares = from_before[0] - shares
    from_after = (
        from_after_shares,
        from_before[1] if from_after_shares else None)
    to_after = _state_after_incoming(to_before, shares, price)
    return from_after, to_after


def create_transfer_stock_event(conn, *, code, from_account_type,
                                from_broker=None, to_account_type,
                                to_broker=None, shares, event_date,
                                source_type="transfer"):
    """Register a transfer / reprice pair (Issue #133 133b): the
    source key loses `shares` (price NULL) and the destination key
    gains them, both as kind='transfer' events sharing one
    event_group_id, distinguished by source_type. A transfer
    inherits the source key's derived average acquisition price
    just before the event; a reprice instead uses the latest daily
    snapshot close on or before the event date, returned as
    used_price / used_price_date. Raises LinkageError (422) for a
    same-key pair, an unregistered broker, an account type outside
    the allowlist, insufficient source shares, or (reprice) a
    missing snapshot. Returns a dict with both recorded rows."""
    from_broker = from_broker or None
    to_broker = to_broker or None
    _validate_account_type_value(from_account_type)
    _validate_account_type_value(to_account_type)
    from_key = (code, from_account_type, from_broker)
    to_key = (code, to_account_type, to_broker)
    if from_key == to_key:
        raise LinkageError("移管元と移管先が同じキーです")
    _validate_broker(conn, from_broker)
    _validate_broker(conn, to_broker)
    from_holding = _holding_row_key(conn, *from_key)
    to_holding = _holding_row_key(conn, *to_key)
    from_before = _stock_event_state_before(
        conn, from_key, event_date, from_holding, kind="transfer")
    if from_before[0] < shares:
        raise LinkageError("移管元の株数が不足しています")
    to_before = _stock_event_state_before(
        conn, to_key, event_date, to_holding, kind="transfer")
    used_price = None
    used_price_date = None
    if source_type == "reprice":
        snap = conn.execute(
            "SELECT * FROM daily_snapshots WHERE code = %s"
            " AND snap_date <= %s AND close_price IS NOT NULL"
            " ORDER BY snap_date DESC LIMIT 1",
            (code, event_date),
        ).fetchone()
        if snap is None:
            raise LinkageError(
                "単価付け替えに使う終値のスナップショットがありません")
        price = Decimal(str(snap["close_price"]))
        used_price = price
        used_price_date = snap["snap_date"]
    else:
        price = (Decimal(str(from_before[1]))
                 if from_before[1] is not None else None)
    from_after, to_after = _pair_after_states(
        from_before, to_before, shares, price)
    group_id, from_row, to_row = _record_transfer_pair(
        conn, source_type=source_type, event_date=event_date,
        from_key=from_key, from_holding=from_holding,
        from_delta=-shares, from_before=from_before,
        from_after=from_after, to_key=to_key, to_holding=to_holding,
        to_delta=shares, to_price=price, to_before=to_before,
        to_after=to_after)
    return {
        "id": from_row["id"], "code": code, "kind": "transfer",
        "source_type": source_type, "event_group_id": group_id,
        "event_date": event_date, "from_event": from_row,
        "to_event": to_row, "used_price": used_price,
        "used_price_date": used_price_date,
    }


def create_code_change_stock_event(conn, *, code, new_code,
                                   account_type, broker=None,
                                   event_date, allocated_shares):
    """Register a code change pair (Issue #133 133b): the old key
    is emptied (all its derived shares) and the new key (new_code x
    the same account / broker) starts with `allocated_shares`,
    carrying over the old key's total acquisition amount, so its
    average price is total / allocated_shares. The caller resolves
    and registers the new code's name in the stock master first.
    Raises LinkageError (422) for the same code, an unregistered
    broker, an account type outside the allowlist, or no holding
    on the old key. Returns a dict with both recorded rows."""
    broker = broker or None
    if new_code == code:
        raise LinkageError("新しい銘柄コードが元の銘柄と同じです")
    _validate_account_type_value(account_type)
    _validate_broker(conn, broker)
    from_key = (code, account_type, broker)
    to_key = (new_code, account_type, broker)
    from_holding = _holding_row_key(conn, *from_key)
    to_holding = _holding_row_key(conn, *to_key)
    from_before = _stock_event_state_before(
        conn, from_key, event_date, from_holding, kind="transfer")
    if from_before[0] == 0:
        raise LinkageError("銘柄変更元の保有がありません")
    to_before = _stock_event_state_before(
        conn, to_key, event_date, to_holding, kind="transfer")
    total = (Decimal(from_before[0]) * Decimal(str(from_before[1]))
             if from_before[1] is not None else None)
    price = total / Decimal(allocated_shares) if total is not None else None
    # The source side empties completely; the destination side gains
    # allocated_shares at the carried-over price.
    from_after = (0, None)
    _, to_after = _pair_after_states(
        (0, None), to_before, allocated_shares, price)
    group_id, from_row, to_row = _record_transfer_pair(
        conn, source_type="code_change", event_date=event_date,
        from_key=from_key, from_holding=from_holding,
        from_delta=-from_before[0], from_before=from_before,
        from_after=from_after, to_key=to_key, to_holding=to_holding,
        to_delta=allocated_shares, to_price=price,
        to_before=to_before, to_after=to_after)
    return {
        "id": from_row["id"], "code": code, "kind": "transfer",
        "source_type": "code_change", "event_group_id": group_id,
        "event_date": event_date, "from_event": from_row,
        "to_event": to_row, "used_price": None,
        "used_price_date": None,
    }
