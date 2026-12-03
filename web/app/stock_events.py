"""株式イベントのサービス層。

services.py から切り出した stock events 節（Issue #181 単位6）。
振る舞いは変えない（純粋な移動）。

関数は接続済みの conn を受け取り、呼び出し側がコミットする。
"""

import math
import uuid
from decimal import Decimal
from fractions import Fraction

from app.config import ACCOUNT_TYPES
from app.derivation import (
    derive_state,
)
from app.derivation_trace import (
    _delete_preview_dict,
    _derived_prefix_before_event,
    _simulated_voided,
)
from app.linkage import (
    LinkageError,
    _ensure_starting_baseline,
    _has_new_model_events,
    _holding_row_key,
    _holding_state,
    _key_events,
    _rebuild_key,
    _validate_broker,
)


# ------------------------------------------------------- stock events (133a)
# Issue #133: 株式イベント（売買以外の出来事）のうち、133a では
# 比率イベント（株式分割・併合、kind="ratio"）だけを登録する。
# 比率イベントは delta を持たず、倍率（ratio）を記録し、保有は
# 導出で再構築される（株数は floor(株数×倍率)、平均取得単価は
# 倍率で割る）。併合で端数（変換後単位で1株未満）が出る場合は
# 端数の売却として扱い、その単価を price に記録する。

_STOCK_EVENT_KINDS = ("ratio", "transfer", "other_acquisition")


def _derived_state_before_event(conn, key, target):
    """The derived (shares, avg_price) just before `target` is
    processed, in the derivation's processing order (the shares
    counterpart of _derived_avg_before_event): earlier dates in
    full, and on the target's own date the baseline / ratio events
    recorded before it plus the deltas recorded before it. The
    target itself is excluded; corrections count when their target
    event is included."""
    return derive_state(_derived_prefix_before_event(
        _key_events(conn, *key), target))


def _ratio_fraction(shares_before, ratio):
    """The fractional part of shares_before x ratio, as a Decimal
    in [0, 1): the part that does not make a whole converted share."""
    product = Decimal(shares_before) * ratio
    return product - math.floor(product)


def _ratio_fraction_exact(shares_before, ratio_from, ratio_to):
    """The fractional part of shares_before x (ratio_to / ratio_from),
    as an exact Fraction in [0, 1). The Decimal quotient of the ratio
    is a finite-digit approximation when the ratio is a repeating
    decimal (e.g. 1/3), which made a fractionless consolidation look
    fractional; the fraction form stays exact."""
    product = Fraction(shares_before * ratio_to, ratio_from)
    return product - math.floor(product)


def _fraction_to_decimal(value):
    """An exact Fraction as a Decimal (the presentation value for
    list rows; judgement and derivation stay in Fraction / integer
    arithmetic)."""
    return Decimal(value.numerator) / Decimal(value.denominator)


def create_stock_event(conn, *, code, account_type, broker=None,
                       event_date, ratio_from, ratio_to,
                       fraction_price=None):
    """Register a ratio stock event (split / consolidation) and
    rebuild the key's holding. Raises LinkageError (422) for an
    unregistered broker or a fractional share without its price.
    Returns the recorded event row."""
    broker = broker or None
    _validate_broker(conn, broker)
    ratio = Decimal(ratio_to) / Decimal(ratio_from)
    key = (code, account_type, broker)
    holding = _holding_row_key(conn, *key)
    # The event is not recorded yet, so its id is beyond every
    # existing one: in processing order a ratio applies after this
    # date's baselines / ratios and before this date's deltas.
    before = _stock_event_state_before(
        conn, key, event_date, holding, kind="ratio")
    fraction = _ratio_fraction_exact(before[0], ratio_from, ratio_to)
    if fraction > 0 and fraction_price is None:
        raise LinkageError(
            "端数が出るため、端数の売却単価を入力してください")
    price = Decimal(str(fraction_price)) if fraction > 0 else None
    _ensure_starting_baseline(
        conn, code=code, account_type=account_type, broker=broker,
        on_date=event_date, holding=holding)
    shares_after = (before[0] * ratio_to) // ratio_from
    avg_after = (
        before[1] * ratio_from / ratio_to
        if shares_after and before[1] is not None else None)
    row = conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, ratio, ratio_from,"
        " ratio_to, price, shares_before, shares_after,"
        " avg_price_before, avg_price_after)"
        " VALUES (%s,%s,%s,'ratio','manual',NULL,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        " RETURNING *",
        (code, account_type, broker, event_date, ratio, ratio_from,
         ratio_to, price, before[0], shares_after, before[1], avg_after),
    ).fetchone()
    _rebuild_key(conn, *key)
    return row


def create_other_acquisition_stock_event(conn, *, code, account_type,
                                         broker=None, shares, price,
                                         event_date):
    """Register an other-acquisition stock event (Issue #133 133c):
    shares acquired other than by purchase (inheritance / gift),
    recorded as a single kind='other_acquisition' event with
    delta_shares=+shares and price=the inherited per-share price
    (no event_group_id). The derivation mixes the inherited price
    into the key's weighted average like any other positive delta.
    A key that still lives only as a holdings row first gets its
    starting baseline. Raises LinkageError (422) for an account
    type outside the allowlist or an unregistered broker.
    Returns the recorded event row."""
    broker = broker or None
    _validate_account_type_value(account_type)
    _validate_broker(conn, broker)
    price = Decimal(str(price))
    key = (code, account_type, broker)
    holding = _holding_row_key(conn, *key)
    before = _stock_event_state_before(
        conn, key, event_date, holding, kind="other_acquisition")
    shares_after, avg_after = _state_after_incoming(before, shares, price)
    _ensure_starting_baseline(
        conn, code=code, account_type=account_type, broker=broker,
        on_date=event_date, holding=holding)
    row = conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, delta_shares, price,"
        " shares_before, shares_after, avg_price_before,"
        " avg_price_after)"
        " VALUES (%s,%s,%s,'other_acquisition','manual',NULL,%s,%s,%s,"
        "%s,%s,%s,%s)"
        " RETURNING *",
        (code, account_type, broker, event_date, shares, price,
         before[0], shares_after, before[1], avg_after),
    ).fetchone()
    _rebuild_key(conn, *key)
    return row


def _stock_event_fraction_and_profit(conn, event):
    """(fraction_shares, fraction_profit) of a ratio event, from
    the derived state just before it: the fraction is the part of
    shares_before x ratio below one converted share, and its
    profit is fraction x price - fraction x (avg_before / ratio).
    Both are None when the event has no fraction."""
    if event.get("kind") != "ratio" or event.get("ratio") is None:
        return None, None
    key = (event["code"], event["account_type"], event["broker"])
    shares_before, avg_before = _derived_state_before_event(
        conn, key, event)
    ratio_from = event.get("ratio_from")
    ratio_to = event.get("ratio_to")
    if ratio_from is not None and ratio_to is not None:
        # Same exact fraction arithmetic as registration: the
        # converted average is avg_before x ratio_from / ratio_to.
        fraction = _ratio_fraction_exact(
            shares_before, ratio_from, ratio_to)
        if fraction == 0:
            return None, None
        profit = None
        if event.get("price") is not None and avg_before is not None:
            price = Fraction(Decimal(str(event["price"])))
            avg_after = Fraction(avg_before) * ratio_from / ratio_to
            profit = _fraction_to_decimal(
                fraction * price - fraction * avg_after)
        return _fraction_to_decimal(fraction), profit
    ratio = Decimal(str(event["ratio"]))
    fraction = _ratio_fraction(shares_before, ratio)
    if fraction == 0:
        return None, None
    profit = None
    if event.get("price") is not None and avg_before is not None:
        price = Decimal(str(event["price"]))
        profit = fraction * price - fraction * (avg_before / ratio)
    return fraction, profit


def list_stock_events(conn):
    """The stock events for the history screen: live (not voided)
    ratio / transfer / other_acquisition events, oldest first,
    with events sharing an event_group_id folded into one row.
    Ratio rows carry their fractional shares and, when a price is
    recorded, the fraction's profit."""
    rows = conn.execute(
        "SELECT e.*, s.name AS name FROM holding_events e"
        " LEFT JOIN stocks s ON s.code = e.code"
        " WHERE e.kind = ANY(%s) AND e.voided_at IS NULL"
        " AND e.event_date IS NOT NULL ORDER BY e.event_date, e.id",
        (list(_STOCK_EVENT_KINDS),),
    ).fetchall()
    result = []
    seen_groups = set()
    by_group = {}
    for row in rows:
        group = row.get("event_group_id")
        if group is not None:
            by_group.setdefault(group, []).append(row)
    for row in rows:
        group = row.get("event_group_id")
        if group is not None:
            if group in seen_groups:
                continue
            seen_groups.add(group)
        item = dict(row)
        fraction, profit = _stock_event_fraction_and_profit(conn, item)
        item["fraction_shares"] = fraction
        item["fraction_profit"] = profit
        if group is not None and len(by_group.get(group, [])) > 1 \
                and item.get("kind") == "transfer":
            item = _fold_transfer_pair(item, by_group[group])
        result.append(item)
    return result


def _fmt_event_amount(value):
    """A price / amount for display: integral values without a
    decimal part (1500, not 1500.00)."""
    if value is None:
        return ""
    d = Decimal(str(value))
    if d == d.to_integral_value():
        return str(int(d))
    return str(d.normalize())


def _key_label(account_type, broker):
    if broker:
        return f"{account_type}／{broker}"
    return f"{account_type}"


def _fold_transfer_pair(first, pair):
    """Fold a transfer pair (two transfer events sharing an
    event_group_id) into one list row: the outgoing side (negative
    delta) is the base, and the row carries both keys, the moved
    share count, the incoming side's price and a display detail
    string so the history screen can show 元 → 先 in one line."""
    from_event = next(
        (e for e in pair if (e.get("delta_shares") or 0) < 0), pair[0])
    to_event = next((e for e in pair if e is not from_event), pair[-1])
    item = dict(from_event)
    item["from_code"] = from_event["code"]
    item["to_code"] = to_event["code"]
    item["from_account_type"] = from_event["account_type"]
    item["from_broker"] = from_event["broker"]
    item["to_account_type"] = to_event["account_type"]
    item["to_broker"] = to_event["broker"]
    item["shares"] = abs(from_event.get("delta_shares") or 0)
    item["allocated_shares"] = to_event.get("delta_shares")
    item["price"] = to_event.get("price")
    item["name"] = first.get("name")
    if item.get("source_type") == "code_change":
        item["detail"] = (
            f"{from_event['code']} → {to_event['code']}"
            f"（{_key_label(from_event['account_type'], from_event['broker'])}）"
            f"、{to_event.get('delta_shares')}株")
    else:
        detail = (
            f"{_key_label(from_event['account_type'], from_event['broker'])}"
            f" → {_key_label(to_event['account_type'], to_event['broker'])}"
            f"、{abs(from_event.get('delta_shares') or 0)}株")
        if item.get("source_type") == "reprice" \
                and to_event.get("price") is not None:
            detail += f"、単価 {_fmt_event_amount(to_event['price'])}円"
        item["detail"] = detail
    return item



def _stock_event_state_before(conn, key, event_date, holding, kind=None):
    """The state just before a new stock event of `kind` on
    `event_date`, in the derivation's processing order: derived
    from the key's events when it already lives on the new model,
    otherwise the holdings row's state (the ratio events' rule).
    The new event's kind decides where it sits on its own date:
    a ratio before that date's deltas, a delta (transfer /
    other_acquisition) after all of that date's existing deltas."""
    if _has_new_model_events(conn, *key):
        return _derived_state_before_event(
            conn, key,
            {"id": None, "event_date": event_date, "kind": kind})
    return _holding_state(holding)


def _validate_account_type_value(account_type):
    if account_type not in ACCOUNT_TYPES:
        raise LinkageError(
            "口座は" + "・".join(ACCOUNT_TYPES)
            + "のいずれかを指定してください")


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


def _state_after_incoming(before, shares, price):
    """The (shares, avg_price) state after `shares` arrive at
    `price`: the incoming price is averaged into the existing
    average, weighted by shares, and a key with no shares or no
    average simply takes the incoming price."""
    shares_after = before[0] + shares
    if shares_after == 0:
        return (0, None)
    if before[0] == 0 or before[1] is None or price is None:
        return (shares_after, price)
    avg_after = (
        Decimal(before[0]) * Decimal(str(before[1]))
        + Decimal(shares) * Decimal(str(price))) / Decimal(shares_after)
    return (shares_after, avg_after)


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


def _stock_event_group(conn, event_id):
    """The live stock event with `event_id` plus every live event
    sharing its event_group_id, or None when there is no such live
    stock event (unknown id or already voided)."""
    target = conn.execute(
        "SELECT * FROM holding_events WHERE id = %s", (event_id,)
    ).fetchone()
    if target is None or target["voided_at"] is not None \
            or target["kind"] not in _STOCK_EVENT_KINDS:
        return None
    group = target.get("event_group_id")
    if group is None:
        return [target]
    return conn.execute(
        "SELECT * FROM holding_events WHERE event_group_id = %s"
        " AND voided_at IS NULL ORDER BY id",
        (group,),
    ).fetchall()


def _stock_event_keys(group):
    """The distinct (code, account_type, broker) keys of a stock
    event group, in first-appearance order."""
    keys = []
    for e in group:
        key = (e["code"], e["account_type"], e["broker"])
        if key not in keys:
            keys.append(key)
    return keys


def preview_delete_stock_event(conn, event_id):
    """Preview voiding a stock event: returns ('not_found', None)
    or ('ok', preview), where the preview lists, per affected key,
    the derived shares / average price before and after the void.
    Nothing changes."""
    group = _stock_event_group(conn, event_id)
    if group is None:
        return "not_found", None
    void_ids = {e["id"] for e in group}
    keys = _stock_event_keys(group)
    entries = []
    for key in keys:
        events = _key_events(conn, *key)
        shares_before, avg_before = derive_state(events)
        simulated = _simulated_voided(
            events, lambda e: e.get("id") in void_ids)
        shares_after, avg_after = derive_state(simulated)
        entries.append({
            "code": key[0], "account_type": key[1], "broker": key[2],
            **_delete_preview_dict(
                (shares_before, avg_before), (shares_after, avg_after)),
        })
    return "ok", {"keys": entries}


def delete_stock_event(conn, event_id):
    """Void a stock event (both sides of a pair together) and
    rebuild the affected keys. Returns 'not_found' or 'ok'."""
    group = _stock_event_group(conn, event_id)
    if group is None:
        return "not_found"
    keys = _stock_event_keys(group)
    conn.execute(
        "UPDATE holding_events SET voided_at = now()"
        " WHERE id = ANY(%s)",
        ([e["id"] for e in group],),
    )
    for key in keys:
        _rebuild_key(conn, *key)
    return "ok"
