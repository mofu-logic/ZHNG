"""売買・約定のサービス層。

services.py から切り出した売買節・executions 節（Issue #181 単位8）。
振る舞いは変えない（純粋な移動）。

関数は接続済みの conn を受け取り、呼び出し側がコミットする。
"""

from datetime import datetime
from decimal import Decimal

from app.config import (
    JST,
    TRADE_STATUSES,
)
from app.core.judgments import (
    get_stock_judgment,
    normalize_policy,
    set_stock_policy,
)
from app.core.legacy_linkage import (
    _delete_legacy_trade,
)
from app.core.linkage import (
    ExecutionConflictError,
    LinkageError,
    _derive_key_upto,
    _effective_buy_executed,
    _ensure_starting_baseline,
    _has_new_model_events,
    _holding_row_key,
    _holding_state,
    _is_fully_executed,
    _rebuild_key,
    _record_delta_event,
    _require_baseline_choice,
    _upsert_stock,
    _validate_broker,
    _validate_execution,
    _void_trade_delta_events,
    buy_linkage_applies,
    final_buy_status,
)


def create_buy(conn, *, code, name, avg_price, shares,
               policy, trigger_note, note, status, account_type=None,
               order_start_date=None, executed_date=None,
               executed_shares=None, broker=None,
               baseline_included=None):
    broker = broker or None
    final_status = final_buy_status(status)
    linkage = buy_linkage_applies(
        account_type=account_type, status=status, shares=shares,
        avg_price=avg_price, executed_shares=executed_shares)
    if linkage:
        # The baseline choice is judged before any other
        # validation (spec 3.5): nothing is registered until the
        # user chooses.
        _require_baseline_choice(
            conn, code=code, account_type=account_type, broker=broker,
            event_date=executed_date,
            delta_shares=_effective_buy_executed(
                status=status, shares=shares,
                executed_shares=executed_shares),
            price=avg_price, baseline_included=baseline_included)
    _validate_broker(conn, broker)
    _validate_execution(order_shares=shares,
                        executed_shares=executed_shares,
                        executed_date=executed_date)
    _upsert_stock(conn, code, name)
    # 方針は銘柄に対して1つ（Issue #582）。買い注文で方針が
    # 送られたら（空文字は「消す」）銘柄の方針へ反映し、送られ
    # なければ（None）既存の方針をそのまま引き継ぐ。候補を
    # 買っても方針が消えないのはこのため。
    if policy is not None:
        set_stock_policy(conn, code, policy)
        effective_policy = normalize_policy(policy) or None
    else:
        judgment = get_stock_judgment(conn, code)
        effective_policy = judgment["policy"] if judgment else None
    row = conn.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " trigger_note, note, status, account_type,"
        " order_start_date, executed_date, executed_shares, broker)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        " RETURNING *",
        (code, name, avg_price, shares,
         trigger_note, note, final_status, account_type,
         order_start_date, executed_date, executed_shares, broker),
    ).fetchone()
    row = dict(row, policy=effective_policy)
    if linkage:
        _apply_buy_delta(conn, row,
                         not_in_baseline=baseline_included is False)
    return row


def _apply_buy_delta(conn, lot, *, not_in_baseline=False):
    """Post a buy's executed shares as a new-model delta event and
    rebuild the key's holding from the event list."""
    code = lot["code"]
    account_type = lot["account_type"]
    broker = lot["broker"]
    executed = _effective_buy_executed(
        status=lot["status"], shares=lot["shares"],
        executed_shares=lot["executed_shares"])
    event_date = lot["executed_date"] or datetime.now(JST).date()
    price = Decimal(str(lot["avg_price"]))
    holding = _holding_row_key(conn, code, account_type, broker)
    _ensure_starting_baseline(
        conn, code=code, account_type=account_type, broker=broker,
        on_date=event_date, holding=holding)
    before = _holding_state(holding)
    if holding is None:
        after = (executed, price)
    else:
        total = holding["shares"] + executed
        new_avg = (
            holding["avg_price"] * holding["shares"] + price * executed
        ) / total
        after = (total, new_avg)
    _record_delta_event(
        conn, code=code, account_type=account_type, broker=broker,
        kind="buy", source_type="buy_lot", source_id=lot["id"],
        delta_shares=executed, price=price, event_date=event_date,
        before=before, after=after, not_in_baseline=not_in_baseline)
    _rebuild_key(conn, code, account_type, broker)



# ------------------------------------------------ executions (129b)
# Issue #129, spec 3.1: "約定を追加する" adds one execution (date,
# shares, price) to an open order. The progress is posted as a delta
# event under the original trade's source (kind buy/sell, the
# execution price in price) and the holding is rebuilt through the
# derivation, exactly like the 129a registration deltas. The trade
# record's executed_shares becomes the executed total and its
# executed_date the latest execution date. Orders without an
# account type record the progress and run the same validation but
# post no event, so their holdings never move.


def _validate_execution_addition(row, *, order_shares, add_shares,
                                 executed_date):
    """Checks shared by buy/sale execution additions: a cancelled
    order takes no more executions (409, spec 3.7), a legacy row
    whose executed_shares is NULL is outside the execution model,
    and the shared registration checks (total may not exceed the
    order, the executed date may not be in the future) apply to the
    new executed total."""
    if row["cancelled_at"] is not None:
        raise ExecutionConflictError(
            "取り消した注文には約定を追加できません"
        )
    if row["executed_shares"] is None:
        raise LinkageError(
            "約定株数が記録されていない履歴には約定を追加できません"
        )
    _validate_execution(
        order_shares=order_shares,
        executed_shares=row["executed_shares"] + add_shares,
        executed_date=executed_date)


def _execution_totals(row, add_shares, executed_date):
    """The trade record's new (executed_shares, executed_date)
    after an addition: shares accumulate, the date is the latest
    execution date."""
    new_date = executed_date
    if row["executed_date"] is not None:
        new_date = max(row["executed_date"], executed_date)
    return row["executed_shares"] + add_shares, new_date


def _point_in_time_state(conn, *, code, account_type, broker,
                         on_date, holding):
    """The holding state at a trade's point in time (spec 3.1): a
    key with new-model events derives up to that date, a key
    without them uses its current holdings row."""
    if _has_new_model_events(conn, code, account_type, broker):
        return _derive_key_upto(conn, code, account_type, broker,
                                on_date)
    return _holding_state(holding)


def add_buy_execution(conn, lot_id, *, executed_date,
                      executed_shares, price, baseline_included=None):
    """Add one execution to a buy order. Returns (outcome, row):
    'not_found' carries no row, 'ok' the updated buy_lots row.
    Validation failures raise LinkageError (422) or
    ExecutionConflictError (409) and change nothing."""
    row = conn.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()
    if row is None:
        return "not_found", None
    # _baseline_choice no-ops for orders without an account type,
    # so no guard is needed here (same for add_sale_execution).
    _require_baseline_choice(
        conn, code=row["code"], account_type=row["account_type"],
        broker=row["broker"], event_date=executed_date,
        delta_shares=executed_shares, price=price,
        baseline_included=baseline_included)
    _validate_execution_addition(
        row, order_shares=row["shares"], add_shares=executed_shares,
        executed_date=executed_date)
    new_total, new_date = _execution_totals(
        row, executed_shares, executed_date)
    if row["account_type"] is not None:
        code = row["code"]
        account_type = row["account_type"]
        broker = row["broker"]
        price_dec = Decimal(str(price))
        holding = _holding_row_key(conn, code, account_type, broker)
        before = _point_in_time_state(
            conn, code=code, account_type=account_type,
            broker=broker, on_date=executed_date, holding=holding)
        _ensure_starting_baseline(
            conn, code=code, account_type=account_type,
            broker=broker, on_date=executed_date, holding=holding)
        total = before[0] + executed_shares
        if before[0] == 0:
            after = (total, price_dec)
        elif before[1] is None:
            after = (total, None)
        else:
            after = (total, (
                Decimal(str(before[1])) * before[0]
                + price_dec * executed_shares) / total)
        _record_delta_event(
            conn, code=code, account_type=account_type,
            broker=broker, kind="buy", source_type="buy_lot",
            source_id=lot_id, delta_shares=executed_shares,
            price=price_dec, event_date=executed_date,
            before=before, after=after,
            not_in_baseline=baseline_included is False)
        _rebuild_key(conn, code, account_type, broker)
    row = conn.execute(
        "UPDATE buy_lots SET executed_shares = %s,"
        " executed_date = %s WHERE id = %s RETURNING *",
        (new_total, new_date, lot_id),
    ).fetchone()
    return "ok", row


def add_sale_execution(conn, sale_id, *, executed_date,
                       executed_shares, price, baseline_included=None):
    """Add one execution to a sale order. Same outcomes and errors
    as add_buy_execution. The coverage check uses the derivation
    up to the execution date (spec 3.1): the holding at that point
    must cover the execution. The profit is not accumulated here:
    a linked sale always carries the derived value, which the
    rebuild recalculates from the delta events (Issue #588), and
    the returned row is read after that recalculation."""
    row = conn.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()
    if row is None:
        return "not_found", None
    baseline_choice = _require_baseline_choice(
        conn, code=row["code"], account_type=row["account_type"],
        broker=row["broker"], event_date=executed_date,
        delta_shares=-executed_shares, price=price,
        baseline_included=baseline_included)
    _validate_execution_addition(
        row, order_shares=row["sell_shares"],
        add_shares=executed_shares, executed_date=executed_date)
    new_total, new_date = _execution_totals(
        row, executed_shares, executed_date)
    if row["account_type"] is not None:
        code = row["code"]
        account_type = row["account_type"]
        broker = row["broker"]
        price_dec = Decimal(str(price))
        holding = _holding_row_key(conn, code, account_type, broker)
        shares_at, avg_at = _point_in_time_state(
            conn, code=code, account_type=account_type,
            broker=broker, on_date=executed_date, holding=holding)
        # Coverage (spec 3.1): without a baseline choice the
        # holding at the execution date must cover the execution.
        # An included execution is absorbed by the baseline and
        # exempt; a not-included one applies right after the
        # baseline, so it is exempt only when the baseline's state
        # covers it (shares_if_not_included stays non-negative).
        if baseline_choice is None:
            uncovered = shares_at < executed_shares
        elif baseline_included is False:
            uncovered = baseline_choice["shares_if_not_included"] < 0
        else:
            uncovered = False
        if uncovered:
            raise LinkageError(
                "約定株数が保有株数を超えているため、"
                "約定を追加できません"
            )
        _ensure_starting_baseline(
            conn, code=code, account_type=account_type,
            broker=broker, on_date=executed_date, holding=holding)
        remaining = shares_at - executed_shares
        after = (remaining, avg_at) if remaining else (0, None)
        _record_delta_event(
            conn, code=code, account_type=account_type,
            broker=broker, kind="sell", source_type="sale",
            source_id=sale_id, delta_shares=-executed_shares,
            price=price_dec, event_date=executed_date,
            before=(shares_at, avg_at), after=after,
            not_in_baseline=baseline_included is False)
        _rebuild_key(conn, code, account_type, broker)
    # profit / buy_price are left as the rebuild recalculated
    # them (or, for an unlinked sale, as they were); RETURNING
    # reads the final row, so the response agrees with the DB.
    row = conn.execute(
        "UPDATE sales SET executed_shares = %s, executed_date = %s"
        " WHERE id = %s RETURNING *",
        (new_total, new_date, sale_id),
    ).fetchone()
    return "ok", row


def cancel_buy(conn, lot_id):
    """Mark a buy cancelled. Cancelling only records cancelled_at,
    for new-model and legacy trades alike (Issue #130): cancelling
    an order cuts off its unexecuted remainder (spec 3.7), so the
    executed part keeps standing and holdings are never touched.
    Returns (outcome, row): 'not_found', 'already' and
    'fully_executed' (a fully executed order has no remainder to
    cut off, spec 3.7) map to 404/409/409 at the API layer, 'ok'
    carries the updated row."""
    row = conn.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()
    if row is None:
        return "not_found", None
    if row["cancelled_at"] is not None:
        return "already", row
    if _is_fully_executed(row["shares"], row["executed_shares"],
                          row["status"]):
        return "fully_executed", row
    row = conn.execute(
        "UPDATE buy_lots SET cancelled_at = now() WHERE id = %s"
        " RETURNING *",
        (lot_id,),
    ).fetchone()
    return "ok", row


def delete_buy(conn, lot_id):
    """Delete a buy lot. A buy with new-model delta events has them
    all voided and its keys rebuilt (spec 3.2), with no ordering
    constraint; this also applies to an already-cancelled buy,
    whose cancel only marked it, so the void happens here. A buy
    with only legacy linkage events is brought onto the same model
    first (_delete_legacy_trade). Returns 'not_found' or
    'deleted'."""
    row = conn.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()
    if row is None:
        return "not_found"
    if not _void_trade_delta_events(conn, "buy_lot", lot_id):
        _delete_legacy_trade(
            conn, source_type="buy_lot", source_id=lot_id,
            kind="buy", row=row)
    conn.execute("DELETE FROM buy_lots WHERE id = %s", (lot_id,))
    return "deleted"


def create_sale(conn, *, code, name, buy_price,
                sell_price, sell_shares, executed_shares, order_start_date,
                executed_date, profit, status, memo, account_type=None,
                broker=None, baseline_included=None):
    broker = broker or None
    ex = executed_shares or 0
    baseline_choice = None
    if account_type is not None and ex > 0:
        # The baseline choice comes before the coverage check
        # (spec 3.5): a sale dated before a baseline is not judged
        # against the holding at its own date until the user has
        # chosen whether the baseline includes it.
        baseline_choice = _require_baseline_choice(
            conn, code=code, account_type=account_type, broker=broker,
            event_date=executed_date or datetime.now(JST).date(),
            delta_shares=-ex, price=sell_price,
            baseline_included=baseline_included)
    _validate_broker(conn, broker)
    _validate_execution(order_shares=sell_shares,
                        executed_shares=executed_shares,
                        executed_date=executed_date)
    event_date = executed_date or datetime.now(JST).date()
    holding = None
    shares_at = None
    avg_at = None
    if account_type is not None:
        # The state at the sale's own point in time (its executed
        # date) decides both coverage and the average price the
        # profit derives from (spec 3.1): a key with new-model
        # events derives up to that date, a key without them uses
        # its current holdings row.
        holding = _holding_row_key(conn, code, account_type, broker)
        if _has_new_model_events(conn, code, account_type, broker):
            shares_at, avg_at = _derive_key_upto(
                conn, code, account_type, broker, event_date)
        elif holding is not None:
            shares_at = holding["shares"]
            avg_at = holding["avg_price"]
    if buy_price is None and avg_at is not None:
        # No buy price was sent: the average price at the sale's
        # point in time is what the profit derives from.
        buy_price = float(avg_at)
    pf = profit
    if pf is None and buy_price is not None and sell_price is not None and ex:
        pf = (sell_price - buy_price) * ex
    if status not in TRADE_STATUSES:
        # "自動" (or anything unspecified): derive from executed shares.
        if sell_shares and ex >= sell_shares:
            status = "約定済"
        elif ex > 0:
            status = "一部約定"
        else:
            status = "注文中"
    if account_type is not None and ex > 0:
        # The sale links by its executed shares: the holding at the
        # sale's point in time must cover them, otherwise the sale
        # itself is refused (LinkageError -> 422, nothing stored).
        # A sale the user placed relative to a baseline (the choice
        # above) is exempt only when the baseline covers it:
        # included sales are absorbed by the baseline, and
        # not-included sales apply right after the baseline, so
        # they are exempt only when the resulting share count
        # (shares_if_not_included) stays non-negative.
        if baseline_choice is None:
            uncovered = shares_at is None or shares_at < ex
        elif baseline_included is False:
            uncovered = baseline_choice["shares_if_not_included"] < 0
        else:
            uncovered = False
        if uncovered:
            raise LinkageError(
                "約定株数が保有株数を超えているため、売却を登録できません"
            )
    _upsert_stock(conn, code, name)
    row = conn.execute(
        "INSERT INTO sales(code, name, buy_price,"
        " sell_price, sell_shares, executed_shares, order_start_date,"
        " executed_date, profit, status, memo, account_type, broker)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (code, name, buy_price, sell_price,
         sell_shares, ex, order_start_date, executed_date, pf, status,
         memo, account_type, broker),
    ).fetchone()
    if account_type is not None and ex > 0:
        _apply_sale_delta(conn, row, holding, event_date,
                          not_in_baseline=baseline_included is False)
        # A linked sale always carries the derived buy_price /
        # profit (Issue #588): the rebuild above recalculated them
        # in the DB, overwriting any explicit input, so re-read
        # the row and return the final values. The API response
        # and the sell_created log then agree with the DB.
        row = conn.execute(
            "SELECT * FROM sales WHERE id = %s", (row["id"],),
        ).fetchone()
    return row


def _apply_sale_delta(conn, sale, holding, event_date, *,
                      not_in_baseline=False):
    """Post a sale's executed shares as a new-model delta event and
    rebuild the key's holding from the event list."""
    code = sale["code"]
    account_type = sale["account_type"]
    broker = sale["broker"]
    ex = sale["executed_shares"]
    _ensure_starting_baseline(
        conn, code=code, account_type=account_type, broker=broker,
        on_date=event_date, holding=holding)
    before = _holding_state(holding)
    remaining = before[0] - ex
    after = (remaining, before[1]) if remaining else (0, None)
    _record_delta_event(
        conn, code=code, account_type=account_type, broker=broker,
        kind="sell", source_type="sale", source_id=sale["id"],
        delta_shares=-ex, price=None, event_date=event_date,
        before=before, after=after, not_in_baseline=not_in_baseline)
    _rebuild_key(conn, code, account_type, broker)


def cancel_sale(conn, sale_id):
    """Mark a sale cancelled. Same rule as cancel_buy: only
    cancelled_at is recorded, for new-model and legacy trades
    alike. Same outcomes as cancel_buy."""
    row = conn.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()
    if row is None:
        return "not_found", None
    if row["cancelled_at"] is not None:
        return "already", row
    if _is_fully_executed(row["sell_shares"], row["executed_shares"],
                          row["status"]):
        return "fully_executed", row
    row = conn.execute(
        "UPDATE sales SET cancelled_at = now() WHERE id = %s"
        " RETURNING *",
        (sale_id,),
    ).fetchone()
    return "ok", row


def delete_sale(conn, sale_id):
    """Delete a sale. Same rule as delete_buy: new-model delta
    events are voided and the keys rebuilt, legacy-only trades are
    brought onto the same model first. Same outcomes as
    delete_buy."""
    row = conn.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()
    if row is None:
        return "not_found"
    if not _void_trade_delta_events(conn, "sale", sale_id):
        _delete_legacy_trade(
            conn, source_type="sale", source_id=sale_id,
            kind="sell", row=row)
    conn.execute("DELETE FROM sales WHERE id = %s", (sale_id,))
    return "deleted"
