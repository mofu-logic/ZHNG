"""売却損益の再計算。

core/corrections.py から切り出した（Issue #441）。導出の処理順に
沿った平均取得単価の算出と、売却の profit / buy_price の再計算を
置く。保有の再導出（linkage._rebuild_key）の後の再計算もここが
担う（Issue #588）。関数は接続済みの conn を受け取り、呼び出し側が
コミットする。
"""

from decimal import Decimal

from app.core.correction_events import (
    _effective_trade_events,
)
from app.core.derivation import (
    derive_state,
)
from app.core.derivation_trace import (
    _derived_prefix_before_event,
)
from app.core.linkage import (
    _key_events,
)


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


def _sale_profit_totals(key_events, sale_events, sale_row):
    """(profit, |delta|-weighted average sum, counted |delta|)
    over a sale's effective delta events: each event contributes
    (its effective price - the derived average acquisition price
    just before it in the derivation's processing order) x |delta|,
    an event's price resolving as its own price, else the sale
    record's sell_price (registration-posted sale events carry
    price=None). Pure over the given event lists so a preview can
    pass lists carrying a synthetic correction. Shared by
    _recalculate_sale_profit (which also derives buy_price from
    the weighted sum) and the correction preview's _sale_profit."""
    profit = Decimal(0)
    weighted = Decimal(0)
    total_abs = 0
    for event in sale_events:
        delta = event["delta_shares"]
        if not delta:
            continue
        count = abs(delta)
        avg_at = derive_state(
            _derived_prefix_before_event(key_events, event))[1]
        if avg_at is None:
            continue
        price = event["price"]
        if price is None:
            price = sale_row["sell_price"]
        if price is None:
            continue
        avg_dec = Decimal(str(avg_at))
        profit += (Decimal(str(price)) - avg_dec) * count
        weighted += avg_dec * count
        total_abs += count
    return profit, weighted, total_abs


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
    profit, weighted, total_abs = _sale_profit_totals(
        _key_events(conn, *key), events, sale)
    if total_abs == 0:
        if sale["profit"] is not None or sale["buy_price"] is not None:
            conn.execute(
                "UPDATE sales SET profit = NULL, buy_price = NULL"
                " WHERE id = %s",
                (sale["id"],),
            )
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


def _recalculate_key_sale_profits(conn, code, account_type, broker):
    """Recalculate profit / buy_price of every sale of one key
    (Issue #588). Called by linkage._rebuild_key after the key's
    holdings row is re-derived, so any operation that changes
    the events before a sale also brings that sale's profit in
    step; events after a sale (a later split / consolidation /
    baseline) never enter its average, so its profit stands.
    Sales without delta events (unlinked manual sales, orders
    with no execution) are left untouched by
    _recalculate_sale_profit."""
    sales = conn.execute(
        "SELECT * FROM sales WHERE code = %s"
        " AND account_type = %s AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchall()
    for sale in sales:
        _recalculate_sale_profit(conn, sale)


def _sale_profit(key_events, sale_events, sale_row):
    """One sale's profit from its effective delta events (the
    _sale_profit_totals rule, shared with
    _recalculate_sale_profit). Returns None when no event counts
    (an executed total of 0 has no profit, Issue #303)."""
    profit, _weighted, total_abs = _sale_profit_totals(
        key_events, sale_events, sale_row)
    if total_abs == 0:
        return None
    return float(profit)
