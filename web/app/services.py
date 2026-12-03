"""売買・マスタ・購入候補のサービス層。

画面と JSON API (/api/v1) が共有する書き込み／読み出しロジック。
導出ロジック（約定状態、売却損益、候補の到達判定）はこの層に
1か所だけ置く。サービス層は割らず、ここにまとめたままにする。

db.py と config.py にのみ依存する（循環 import を作らない）。
関数は接続済みの conn を受け取り、呼び出し側がコミットする。
"""

import math
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from app.derivation import derive_state

from app.brokers import (
    BROKER_REFERENCE_LABELS as BROKER_REFERENCE_LABELS,
    BROKER_REFERENCE_TABLES as BROKER_REFERENCE_TABLES,
    _nonzero_broker_references as _nonzero_broker_references,
    broker_exists as broker_exists,
    broker_reference_counts as broker_reference_counts,
    broker_reference_summary as broker_reference_summary,
    create_broker as create_broker,
    delete_broker as delete_broker,
    list_brokers as list_brokers,
    rename_broker as rename_broker,
)

from app.benefits import (
    BENEFIT_MEMO_FIELDS as BENEFIT_MEMO_FIELDS,
    benefit_deadline_alerts as benefit_deadline_alerts,
    get_benefit_memo_row as get_benefit_memo_row,
    industry_breakdown as industry_breakdown,
    industry_colors as industry_colors,
    industry_shades as industry_shades,
    list_benefit_memo_rows as list_benefit_memo_rows,
    normalize_industry as normalize_industry,
    update_benefit as update_benefit,
    upsert_benefit_memo as upsert_benefit_memo,
)

from app.candidates import (
    candidate_exists as candidate_exists,
    candidates_at_target as candidates_at_target,
    delete_candidate as delete_candidate,
    list_candidate_rows as list_candidate_rows,
    register_candidate as register_candidate,
    update_candidate as update_candidate,
)

from app.import_parsing import (
    IMPORT_FIELDS as IMPORT_FIELDS,
    _IMPORT_INT_FIELDS as _IMPORT_INT_FIELDS,
    ImportFormatError as ImportFormatError,
    ImportRowError as ImportRowError,
    decode_import_text as decode_import_text,
    parse_import_row as parse_import_row,
    resolve_import_rows as resolve_import_rows,
)

from app.linkage import (
    _KEY_WHERE as _KEY_WHERE,
    BaselineChoiceRequired as BaselineChoiceRequired,
    ExecutionConflictError as ExecutionConflictError,
    LinkageError as LinkageError,
    _adjust_starting_baseline as _adjust_starting_baseline,
    _baseline_adjusted_state as _baseline_adjusted_state,
    _baseline_choice as _baseline_choice,
    _convert_legacy_key as _convert_legacy_key,
    _converted_event_plan as _converted_event_plan,
    _delete_legacy_trade as _delete_legacy_trade,
    _derive_key_upto as _derive_key_upto,
    _effective_baseline_shares as _effective_baseline_shares,
    _effective_baseline_state as _effective_baseline_state,
    _effective_buy_executed as _effective_buy_executed,
    _ensure_starting_baseline as _ensure_starting_baseline,
    _has_legacy_events as _has_legacy_events,
    _has_new_model_events as _has_new_model_events,
    _holding_row_key as _holding_row_key,
    _holding_state as _holding_state,
    _is_fully_executed as _is_fully_executed,
    _jst_date as _jst_date,
    _key_events as _key_events,
    _legacy_linkage_event as _legacy_linkage_event,
    _place_baseline_on_key as _place_baseline_on_key,
    _rebuild_key as _rebuild_key,
    _record_baseline_event as _record_baseline_event,
    _record_delta_event as _record_delta_event,
    _require_baseline_choice as _require_baseline_choice,
    _starting_baseline as _starting_baseline,
    _trade_delta_events as _trade_delta_events,
    _trade_row_for_event as _trade_row_for_event,
    _upsert_stock as _upsert_stock,
    _validate_broker as _validate_broker,
    _validate_execution as _validate_execution,
    _void_trade_delta_events as _void_trade_delta_events,
    align_holding as align_holding,
    apply_import_baseline as apply_import_baseline,
    buy_linkage_applies as buy_linkage_applies,
    create_holding as create_holding,
    derive_trade_status as derive_trade_status,
    final_buy_status as final_buy_status,
    get_holding as get_holding,
    list_holding_events as list_holding_events,
    upsert_stock_info as upsert_stock_info,
)

from app.config import (
    ACCOUNT_TYPES,
    JST,
    TRADE_STATUSES,
)


def create_buy(conn, *, code, name, avg_price, shares, purchase_date,
               policy, trigger_note, note, status, account_type=None,
               order_start_date=None, executed_date=None,
               executed_shares=None, broker=None,
               baseline_included=None):
    broker = broker or None
    final_status = final_buy_status(status)
    # Legacy callers that still send only purchase_date keep its
    # meaning: the old 買付日 is the executed date (same fallback as
    # the schema migration for existing rows).
    if executed_date is None:
        executed_date = purchase_date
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
    row = conn.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, purchase_date,"
        " policy, trigger_note, note, status, account_type,"
        " order_start_date, executed_date, executed_shares, broker)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        " RETURNING *",
        (code, name, avg_price, shares, purchase_date, policy,
         trigger_note, note, final_status, account_type,
         order_start_date, executed_date, executed_shares, broker),
    ).fetchone()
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
    as add_buy_execution. The coverage check and the profit use the
    derivation up to the execution date (spec 3.1): the holding at
    that point must cover the execution, and the profit grows by
    (execution price - the average acquisition price at that
    point) x executed shares, accumulated on sales.profit."""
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
    profit = row["profit"]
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
        if avg_at is not None:
            profit = (
                Decimal(str(profit)) if profit is not None
                else Decimal(0)
            ) + (price_dec - Decimal(str(avg_at))) * executed_shares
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
    row = conn.execute(
        "UPDATE sales SET executed_shares = %s, executed_date = %s,"
        " profit = %s WHERE id = %s RETURNING *",
        (new_total, new_date, profit, sale_id),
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


# ------------------------------------------------ trade delete previews (136)
# Issue #136: the delete confirmation dialog shows what deleting a
# trade would do to the holding, computed exactly as the deletion
# itself would leave it (void the trade's new-model delta events;
# for a legacy-only trade follow _delete_legacy_trade's routes --
# no linkage event: no effect; starting baseline: its correction;
# reversed: no effect; otherwise conversion, then void) but with
# every change simulated in memory, so nothing is written.


def _simulated_voided(events, should_void):
    """A copy of `events` with the ones `should_void` selects
    marked voided (in memory only; nothing is written)."""
    return [
        dict(e, voided_at=e.get("voided_at") or datetime.now(JST))
        if should_void(e) else e
        for e in events
    ]


def _delete_preview_dict(before, after):
    return {
        "shares_before": before[0],
        "shares_after": after[0],
        "avg_before": float(before[1]) if before[1] is not None else None,
        "avg_after": float(after[1]) if after[1] is not None else None,
    }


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


# ------------------------------------------------ corrections (130b)
# Issue #130, spec 3.3 / 3.1 (decision B): a linked trade's record
# is corrected by posting a correction event (kind='correction',
# corrects_event_id pointing at the trade's first delta event --
# its primary event) that carries the primary's complete corrected
# values, never by rewriting the original event. The derivation
# merges only the latest correction per target, field by field, so
# the correction must carry event_date / delta_shares / price in
# full. After applying, the trade record is realigned to the
# effective values and sale profits are recalculated: a buy
# correction recalculates every sale of the same key that has
# delta events, a sale correction recalculates that sale itself.

_CORRECTION_MERGE_FIELDS = (
    "event_date", "delta_shares", "price", "abs_shares",
    "abs_avg_price", "ratio",
)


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
    primary = events[0]
    price = primary["price"]
    if price is None:
        price = row["avg_price"] if kind == "buy" else row["sell_price"]
    return {
        "executed_date": primary["event_date"],
        "executed_shares": sum(abs(e["delta_shares"]) for e in events),
        "price": price,
    }


def _derived_avg_before_event(conn, key, target):
    """The derived average acquisition price just before `target`
    is processed, in the derivation's processing order (spec 3.1:
    by date, and within one date by recording order -- derive_state
    groups by event_date and applies each day in id order, with a
    day's baseline / ratio ahead of its deltas). Only events the
    derivation would process before the target count: earlier
    dates in full, and on the target's own date the baseline /
    ratio events plus the deltas recorded before it. A later buy
    recorded on the same day therefore does not enter the average
    of an earlier sale that day. Corrections are included when
    their target event is included (the derivation merges them
    into that event, wherever the correction itself is dated);
    the target's own correction is not, as the target is excluded.
    A sale delta never moves the average (moving-average method),
    so excluding the target itself does not change the result."""
    return derive_state(_derived_prefix_before_event(
        _key_events(conn, *key), target))[1]


def _derived_prefix_before_event(events, target):
    """The events the derivation processes before `target`, in
    list form for derive_state: earlier dates in full, and on the
    target's own date the events processed before it in the
    derivation's order (a day's baseline first, its ratios next in
    id order, then its deltas in id order). A ratio target is
    therefore preceded on its own date only by the baseline and
    the ratios recorded before it, never by that date's deltas; a
    delta target is preceded by the baseline, every ratio and the
    deltas recorded before it. An unrecorded target (id None) sits
    where a newly recorded event of its kind would sit: a ratio
    after that date's existing ratios, a delta after all of that
    date's existing deltas (as if it held the largest id). The
    target itself is excluded; corrections are included when
    their target event is included (the derivation merges them
    into that event, wherever the correction itself is dated)."""
    target_date = target["event_date"]
    target_id = target["id"]
    target_kind = target.get("kind")

    def processed_before(event):
        if target_id is not None and event.get("id") == target_id:
            return False
        on = event.get("event_date")
        if on is None:
            return False
        if on != target_date:
            return on < target_date
        kind = event.get("kind")
        if kind == "baseline":
            return True
        if kind == "ratio":
            if target_kind == "ratio":
                return target_id is None or \
                    (event.get("id") or 0) < target_id
            return True
        if target_kind == "ratio":
            return False
        return target_id is None or (event.get("id") or 0) < target_id

    prefix = []
    included_ids = set()
    for event in events:
        if event.get("kind") in ("correction", "baseline_correction"):
            continue
        if processed_before(event):
            prefix.append(event)
            included_ids.add(event.get("id"))
    for event in events:
        if event.get("kind") in ("correction", "baseline_correction") \
                and event.get("voided_at") is None \
                and event.get("corrects_event_id") in included_ids:
            prefix.append(event)
    return prefix


def _recalculate_sale_profit(conn, sale):
    """Recalculate one sale's profit / buy_price from its delta
    events (spec 3.1 decision B): each event contributes
    (its effective price - the derived average acquisition price
    just before it in the derivation's processing order, with
    that event itself excluded) x |delta|, and
    buy_price is the |delta|-weighted average of those averages.
    An event's effective price resolves as: its correction's
    price, else the event's own price, else the sale record's
    sell_price (registration-posted sale events carry price=None).
    The sales row is updated only when a value actually changed."""
    events = _effective_trade_events(conn, "sale", sale["id"])
    if not events:
        return
    key = (sale["code"], sale["account_type"], sale["broker"])
    profit = Decimal(0)
    weighted = Decimal(0)
    total_abs = 0
    for event in events:
        delta = event["delta_shares"]
        if not delta:
            continue
        count = abs(delta)
        avg_at = _derived_avg_before_event(conn, key, event)
        if avg_at is None:
            continue
        price = event["price"]
        if price is None:
            price = sale["sell_price"]
        if price is None:
            continue
        avg_dec = Decimal(str(avg_at))
        profit += (Decimal(str(price)) - avg_dec) * count
        weighted += avg_dec * count
        total_abs += count
    if total_abs == 0:
        return
    buy_price = weighted / Decimal(total_abs)
    changed = (
        sale["profit"] is None
        or Decimal(str(sale["profit"])) != profit
        or sale["buy_price"] is None
        or Decimal(str(sale["buy_price"])) != buy_price
    )
    if changed:
        conn.execute(
            "UPDATE sales SET profit = %s, buy_price = %s WHERE id = %s",
            (profit, buy_price, sale["id"]),
        )


def _prepare_correction(conn, *, source_type, source_id, kind, row,
                        executed_date, executed_shares, price,
                        convert_legacy, simulated_events=None):
    """Validate a correction and resolve its primary event.

    Returns (effective events, primary event, the primary's new
    signed delta). executed_shares is the trade's corrected
    executed total, so the primary's delta is the total minus the
    other delta events' effective deltas. Raises LinkageError
    (422) for an unlinked trade, a trade without delta events,
    an over-order total, a future date, or a total below the
    other events' deltas. A legacy-only trade is converted onto
    the new model first when convert_legacy is set (apply only;
    a preview must not change state); a preview instead passes
    simulated_events, the in-memory converted event list, and
    resolves the trade's events from it."""
    if row["cancelled_at"] is not None:
        raise LinkageError("取消済みの取引は訂正できません")
    if row["account_type"] is None:
        raise LinkageError("口座区分のない取引は訂正できません")
    if simulated_events is not None:
        events = _effective_events_from_list(
            simulated_events, source_type, source_id)
    else:
        events = _effective_trade_events(conn, source_type, source_id)
    if not events and convert_legacy:
        legacy = _legacy_linkage_event(conn, source_type, source_id, kind)
        if legacy is not None:
            key = (legacy["code"], legacy["account_type"],
                   legacy["broker"])
            _convert_legacy_key(conn, key=key)
            events = _effective_trade_events(conn, source_type, source_id)
    if not events:
        raise LinkageError("約定のない取引は訂正できません")
    order_shares = row["shares"] if kind == "buy" else row["sell_shares"]
    _validate_execution(order_shares=order_shares,
                        executed_shares=executed_shares,
                        executed_date=executed_date)
    primary = events[0]
    others_abs = sum(abs(e["delta_shares"]) for e in events[1:])
    if executed_shares < others_abs:
        raise LinkageError(
            "訂正後の約定株数が他の約定の株数を下回っています")
    sign = 1 if kind == "buy" else -1
    new_delta = sign * (executed_shares - others_abs)
    return events, primary, new_delta


def _preview_correction(conn, *, source_type, source_id, kind, row,
                        executed_date, executed_shares, price):
    """The before/after derived state of a correction, computed
    with a synthetic in-memory correction so nothing changes.
    crosses_baseline_on is the earliest baseline date in the
    interval the primary's date move crosses (departure excluded,
    arrival included), or None."""
    simulated = None
    if not _effective_trade_events(conn, source_type, source_id):
        legacy = _legacy_linkage_event(conn, source_type, source_id, kind)
        if legacy is not None:
            legacy_key = (legacy["code"], legacy["account_type"],
                          legacy["broker"])
            simulated = _simulated_converted_key_events(conn, legacy_key)
    _, primary, new_delta = _prepare_correction(
        conn, source_type=source_type, source_id=source_id, kind=kind,
        row=row, executed_date=executed_date,
        executed_shares=executed_shares, price=price,
        convert_legacy=False, simulated_events=simulated)
    key = (row["code"], row["account_type"], row["broker"])
    events = simulated if simulated is not None else _key_events(conn, *key)
    shares_before, avg_before = derive_state(events)
    synthetic = {
        "id": max((e.get("id") or 0 for e in events), default=0) + 1,
        "kind": "correction",
        "corrects_event_id": primary["id"],
        "event_date": executed_date,
        "delta_shares": new_delta,
        "price": Decimal(str(price)),
        "abs_shares": None,
        "abs_avg_price": None,
        "ratio": None,
        "voided_at": None,
        "not_in_baseline": False,
    }
    shares_after, avg_after = derive_state(events + [synthetic])
    departure = primary["event_date"]
    crosses = None
    if departure is not None and departure != executed_date:
        baseline_dates = sorted({
            e["event_date"] for e in events
            if e.get("kind") == "baseline"
            and e.get("event_date") is not None
            and e.get("voided_at") is None
        })
        if departure < executed_date:
            crossed = [d for d in baseline_dates
                       if departure < d <= executed_date]
        else:
            crossed = [d for d in baseline_dates
                       if executed_date <= d < departure]
        if crossed:
            crosses = min(crossed)
    return {
        **_delete_preview_dict(
            (shares_before, avg_before), (shares_after, avg_after)),
        "crosses_baseline_on": crosses,
    }


def _apply_correction(conn, *, source_type, source_id, kind, row,
                      executed_date, executed_shares, price):
    """Post the correction event, rebuild the key, realign the
    trade record to the effective values, and recalculate the
    affected sale profits. An inconsistent derivation (negative
    shares etc.) does not block the correction."""
    _, primary, new_delta = _prepare_correction(
        conn, source_type=source_type, source_id=source_id, kind=kind,
        row=row, executed_date=executed_date,
        executed_shares=executed_shares, price=price,
        convert_legacy=True)
    key = (primary["code"], primary["account_type"], primary["broker"])
    conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, delta_shares, price,"
        " corrects_event_id)"
        " VALUES (%s,%s,%s,'correction',%s,%s,%s,%s,%s,%s)",
        (key[0], key[1], key[2], source_type, source_id,
         executed_date, new_delta, Decimal(str(price)), primary["id"]),
    )
    _rebuild_key(conn, *key)
    effective = _effective_trade_events(conn, source_type, source_id)
    total = sum(abs(e["delta_shares"]) for e in effective)
    max_date = max(e["event_date"] for e in effective)
    primary_eff = next(e for e in effective if e["id"] == primary["id"])
    primary_price = primary_eff["price"]
    if primary_price is None:
        primary_price = Decimal(str(price))
    if kind == "buy":
        conn.execute(
            "UPDATE buy_lots SET executed_shares = %s,"
            " executed_date = %s, avg_price = %s WHERE id = %s",
            (total, max_date, primary_price, source_id),
        )
        sales = conn.execute(
            "SELECT * FROM sales WHERE code = %s"
            " AND account_type = %s AND broker IS NOT DISTINCT FROM %s",
            key,
        ).fetchall()
        for sale in sales:
            _recalculate_sale_profit(conn, sale)
    else:
        conn.execute(
            "UPDATE sales SET executed_shares = %s,"
            " executed_date = %s, sell_price = %s WHERE id = %s",
            (total, max_date, primary_price, source_id),
        )
        updated = conn.execute(
            "SELECT * FROM sales WHERE id = %s", (source_id,)
        ).fetchone()
        _recalculate_sale_profit(conn, updated)
    return "ok"


def preview_buy_correction(conn, lot_id, *, executed_date,
                           executed_shares, price):
    """Preview a buy correction. Returns ('not_found', None) or
    ('ok', preview dict); validation raises LinkageError (422)."""
    row = conn.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()
    if row is None:
        return "not_found", None
    return "ok", _preview_correction(
        conn, source_type="buy_lot", source_id=lot_id, kind="buy",
        row=row, executed_date=executed_date,
        executed_shares=executed_shares, price=price)


def apply_buy_correction(conn, lot_id, *, executed_date,
                         executed_shares, price):
    """Apply a buy correction. Returns 'not_found' or 'ok';
    validation raises LinkageError (422) and changes nothing
    beyond a legacy conversion already posted by _prepare."""
    row = conn.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()
    if row is None:
        return "not_found"
    return _apply_correction(
        conn, source_type="buy_lot", source_id=lot_id, kind="buy",
        row=row, executed_date=executed_date,
        executed_shares=executed_shares, price=price)


def preview_sale_correction(conn, sale_id, *, executed_date,
                            executed_shares, price):
    """Preview a sale correction. Same outcomes as
    preview_buy_correction."""
    row = conn.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()
    if row is None:
        return "not_found", None
    return "ok", _preview_correction(
        conn, source_type="sale", source_id=sale_id, kind="sell",
        row=row, executed_date=executed_date,
        executed_shares=executed_shares, price=price)


def apply_sale_correction(conn, sale_id, *, executed_date,
                          executed_shares, price):
    """Apply a sale correction. Same outcomes as
    apply_buy_correction."""
    row = conn.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()
    if row is None:
        return "not_found"
    return _apply_correction(
        conn, source_type="sale", source_id=sale_id, kind="sell",
        row=row, executed_date=executed_date,
        executed_shares=executed_shares, price=price)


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
