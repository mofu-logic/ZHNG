"""売買の訂正のサービス層（プレビュー／適用と公開API）と入口。

services.py から切り出した corrections 節（Issue #181 単位7）を
残したモジュール。削除プレビューは app.core.delete_previews へ、
保有状態の訂正は app.core.baseline_corrections へ切り出した
（Issue #199）。関心事ごとの実体は分割先モジュールに置く
（Issue #441）。
- 有効イベントの組み立て・legacy 変換のシミュレーション・
  訂正ダイアログの初期値: correction_events.py
- 売却損益の再計算: sale_profit.py
- プレビュー／適用・公開API（買い／売り）: このモジュール

従来の app.core.corrections 経由の import（services.py の
再エクスポート、delete_previews の参照）はそのまま使えるよう、
分割先の名前をここで再エクスポートする。振る舞いは変えない
（純粋な移動）。関数は接続済みの conn を受け取り、呼び出し側が
コミットする。
"""

from decimal import Decimal

from app.core.correction_events import (
    _CORRECTION_MERGE_FIELDS as _CORRECTION_MERGE_FIELDS,
    _effective_events_from_list,
    _effective_trade_events,
    _executed_total,
    _merge_corrections,
    _simulated_converted_key_events as _simulated_converted_key_events,
    correction_dialog_defaults as correction_dialog_defaults,
)
from app.core.derivation import (
    derive_state,
)
from app.core.derivation_trace import (
    _delete_preview_dict,
)
from app.core.legacy_linkage import (
    _convert_legacy_key,
    _legacy_linkage_event,
)
from app.core.linkage import (
    LinkageError,
    _key_events,
    _rebuild_key,
    _validate_execution,
)
from app.core.sale_profit import (
    _derived_avg_before_event as _derived_avg_before_event,
    _recalculate_sale_profit,
    _sale_profit,
    _sale_profit_totals as _sale_profit_totals,
)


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
    if _executed_total(events) == 0:
        raise LinkageError("約定のない取引は訂正できません")
    order_shares = row["shares"] if kind == "buy" else row["sell_shares"]
    _validate_execution(order_shares=order_shares,
                        executed_shares=executed_shares,
                        executed_date=executed_date)
    primary = events[0]
    others_abs = _executed_total(events[1:])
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
    # 売却の訂正では、実際に変わるのは損益なので、その前後も返す
    # （買いでは対象外で null のまま）。
    profit_before = None
    profit_after = None
    if kind == "sell":
        if simulated is not None:
            sale_events = _effective_events_from_list(
                simulated, source_type, source_id)
        else:
            sale_events = _effective_trade_events(
                conn, source_type, source_id)
        profit_before = _sale_profit(events, sale_events, row)
        profit_after = _sale_profit(
            events + [synthetic],
            _merge_corrections(sale_events, [synthetic]), row)
    departure = primary["event_date"]
    crosses = None
    if departure is not None and executed_date is not None \
            and departure != executed_date:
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
        "profit_before": profit_before,
        "profit_after": profit_after,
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
    # A zeroing correction carries no date of its own, but the
    # correction event still needs one: _key_events only returns
    # dated events, so a dateless correction would be invisible
    # to the derivation rebuild. Fall back to the primary's date
    # (the merge then keeps the primary's date; the trade record
    # itself is set to executed_date=NULL by the total==0 realign
    # below).
    event_date = executed_date if executed_date is not None \
        else primary["event_date"]
    conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, delta_shares, price,"
        " corrects_event_id)"
        " VALUES (%s,%s,%s,'correction',%s,%s,%s,%s,%s,%s)",
        (key[0], key[1], key[2], source_type, source_id,
         event_date, new_delta, Decimal(str(price)), primary["id"]),
    )
    _rebuild_key(conn, *key)
    effective = _effective_trade_events(conn, source_type, source_id)
    total = _executed_total(effective)
    table = "buy_lots" if kind == "buy" else "sales"
    if total == 0:
        # No executions remain: the executed date goes back to
        # none and the order price is kept (the correction's
        # price must not overwrite it).
        conn.execute(
            f"UPDATE {table} SET executed_shares = %s,"
            " executed_date = NULL WHERE id = %s",
            (total, source_id),
        )
    else:
        max_date = max(e["event_date"] for e in effective)
        primary_eff = next(
            e for e in effective if e["id"] == primary["id"])
        primary_price = primary_eff["price"]
        if primary_price is None:
            primary_price = Decimal(str(price))
        price_column = "avg_price" if kind == "buy" else "sell_price"
        conn.execute(
            f"UPDATE {table} SET executed_shares = %s,"
            f" executed_date = %s, {price_column} = %s WHERE id = %s",
            (total, max_date, primary_price, source_id),
        )
    if kind == "buy":
        sales = conn.execute(
            "SELECT * FROM sales WHERE code = %s"
            " AND account_type = %s AND broker IS NOT DISTINCT FROM %s",
            key,
        ).fetchall()
        for sale in sales:
            _recalculate_sale_profit(conn, sale)
    else:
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
