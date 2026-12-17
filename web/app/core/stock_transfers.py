"""移管・付け替え・銘柄変更（対で記録する移動系）のサービス層。

stock_events.py から、移管・付け替え・銘柄変更を対のイベント
として記録する関数群を切り出したモジュール（Issue #199）。
振る舞いは変えない（純粋な移動）。

依存は一方向とする：共有ヘルパー（_stock_event_state_before／
_validate_account_type_value／_state_after_incoming）は
stock_events に置き、このモジュールが stock_events を import
する。stock_events はこのモジュールを import しない
（一覧の組み立てで移管グループを畳む _fold_transfer_group は
表示用ヘルパーとして stock_events に残す）。
"""

import uuid
from decimal import Decimal
from fractions import Fraction

from app.config import ACCOUNT_TYPES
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
                          to_delta, to_price, to_before, to_after,
                          group_id=None):
    """Record one transfer pair: place the starting baselines of
    both keys, insert the outgoing (price NULL) and incoming events
    under one shared event_group_id, and rebuild both keys. A
    caller recording several pairs as one operation (a code change
    over every key) passes one shared group_id for all of them.
    Returns (group_id, from_row, to_row)."""
    _ensure_starting_baseline(
        conn, code=from_key[0], account_type=from_key[1],
        broker=from_key[2], on_date=event_date, holding=from_holding)
    _ensure_starting_baseline(
        conn, code=to_key[0], account_type=to_key[1],
        broker=to_key[2], on_date=event_date, holding=to_holding)
    group_id = group_id or uuid.uuid4().hex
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


def _code_change_source_keys(conn, code, event_date):
    """The keys a code change moves: every (account_type, broker)
    key of `code` that holds shares just before `event_date`, in
    derivation order. Candidate keys come from both the holdings
    rows (keys living only as a row) and the event list (keys
    derived from events, whose row may already be gone); each
    candidate's state just before the event decides. Returns
    [(key, holding_row, before_state)] in account-type / broker
    order."""
    rows = conn.execute(
        "SELECT account_type, broker FROM holdings WHERE code = %s"
        " UNION"
        " SELECT account_type, broker FROM holding_events"
        " WHERE code = %s",
        (code, code),
    ).fetchall()
    candidates = sorted(
        {(row["account_type"], row["broker"]) for row in rows},
        key=lambda k: (ACCOUNT_TYPES.index(k[0])
                       if k[0] in ACCOUNT_TYPES else len(ACCOUNT_TYPES),
                       k[1] or ""))
    sources = []
    for account_type, broker in candidates:
        key = (code, account_type, broker)
        holding = _holding_row_key(conn, *key)
        before = _stock_event_state_before(
            conn, key, event_date, holding, kind="transfer")
        if before[0] > 0:
            sources.append((key, holding, before))
    return sources


def _allocate_code_change_shares(sources, allocated_shares):
    """Split the total allocated shares over the source keys in
    proportion to their shares just before the event, exactly
    (Fraction arithmetic). A fractional share for any key raises
    LinkageError before anything is recorded: the cash settlement
    of fractions is out of scope, and a wrong split must not be
    recorded."""
    total_before = sum(before[0] for _key, _holding, before in sources)
    allocations = []
    for _key, _holding, before in sources:
        share = Fraction(allocated_shares * before[0], total_before)
        if share.denominator != 1:
            raise LinkageError(
                "割り当てられた株数を各口座・証券会社へ比例配分すると"
                "端数が出るため、登録できません。"
                "割り当てられた株数（全口座・全証券会社の合計）を"
                "確認してください")
        allocations.append(int(share))
    return allocations


def create_code_change_stock_event(conn, *, code, new_code,
                                   event_date, allocated_shares):
    """Register a code change for the whole stock (Issue #257):
    every key (account type x broker) holding `code` just before
    `event_date` is emptied, and the matching key of `new_code`
    starts with its proportional share of `allocated_shares` (the
    total over all keys), carrying over that key's total
    acquisition amount, so its average price is the key's amount /
    its allocated shares. An existing holding on a destination key
    averages the carried amount in. All keys' pairs share one
    event_group_id, so the list folds them into one row and a
    delete voids the whole group. The caller resolves and
    registers the new code's name in the stock master first.
    Raises LinkageError (422), recording nothing, for the same
    code, no holding on any key, or a proportional split with a
    fractional share. Returns a dict with the first pair's rows."""
    if new_code == code:
        raise LinkageError("新しい銘柄コードが元の銘柄と同じです")
    sources = _code_change_source_keys(conn, code, event_date)
    if not sources:
        raise LinkageError("銘柄変更元の保有がありません")
    allocations = _allocate_code_change_shares(sources, allocated_shares)
    # Resolve every destination state before recording anything,
    # so a failure cannot leave a partial migration behind.
    moves = []
    for (from_key, from_holding, from_before), allocated in zip(
            sources, allocations):
        to_key = (new_code, from_key[1], from_key[2])
        to_holding = _holding_row_key(conn, *to_key)
        to_before = _stock_event_state_before(
            conn, to_key, event_date, to_holding, kind="transfer")
        total = (Decimal(from_before[0])
                 * Decimal(str(from_before[1]))
                 if from_before[1] is not None else None)
        price = total / Decimal(allocated) if total is not None else None
        # The source side empties completely; the destination side
        # gains its allocated shares at the carried-over price.
        from_after = (0, None)
        _, to_after = _pair_after_states(
            (0, None), to_before, allocated, price)
        moves.append((from_key, from_holding, from_before, from_after,
                      to_key, to_holding, allocated, price,
                      to_before, to_after))
    group_id = uuid.uuid4().hex
    from_row = to_row = None
    for (from_key, from_holding, from_before, from_after, to_key,
         to_holding, allocated, price, to_before, to_after) in moves:
        _, pair_from, pair_to = _record_transfer_pair(
            conn, source_type="code_change", event_date=event_date,
            from_key=from_key, from_holding=from_holding,
            from_delta=-from_before[0], from_before=from_before,
            from_after=from_after, to_key=to_key, to_holding=to_holding,
            to_delta=allocated, to_price=price,
            to_before=to_before, to_after=to_after, group_id=group_id)
        if from_row is None:
            from_row, to_row = pair_from, pair_to
    return {
        "id": from_row["id"], "code": code, "kind": "transfer",
        "source_type": "code_change", "event_group_id": group_id,
        "event_date": event_date, "from_event": from_row,
        "to_event": to_row, "used_price": None,
        "used_price_date": None,
    }
