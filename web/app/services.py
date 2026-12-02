"""売買・マスタ・購入候補のサービス層。

画面と JSON API (/api/v1) が共有する書き込み／読み出しロジック。
導出ロジック（約定状態、売却損益、候補の到達判定）はこの層に
1か所だけ置く。サービス層は割らず、ここにまとめたままにする。

db.py と config.py にのみ依存する（循環 import を作らない）。
関数は接続済みの conn を受け取り、呼び出し側がコミットする。
"""

import colorsys
import csv
import io
import math
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from app.derivation import derive_state

from app.config import (
    ACCOUNT_TYPES,
    INDUSTRY_ALIASES,
    INDUSTRY_PALETTE,
    JST,
    REIT_INDUSTRY,
    TRADE_STATUSES,
    TSE_INDUSTRIES,
    UNCLASSIFIED_INDUSTRY,
)


class LinkageError(Exception):
    """A trade cannot be linked to holdings as requested (the
    caller turns this into a 422 and nothing is registered)."""


class BaselineChoiceRequired(Exception):
    """A trade on or before a baseline needs the user's choice of
    whether the baseline already includes it (spec 3.5). Carries
    the choice figures; the caller turns this into a 409 and
    nothing is registered."""

    def __init__(self, choice):
        super().__init__("基点に含まれているか選択してください")
        self.choice = choice


class ExecutionConflictError(Exception):
    """An execution cannot be added because of the order's current
    state (the caller turns this into a 409 and nothing changes)."""


def _upsert_stock(conn, code, name):
    if code and name:
        conn.execute(
            "INSERT INTO stocks(code, name) VALUES (%s, %s)"
            " ON CONFLICT(code) DO NOTHING",
            (code, name),
        )


def upsert_stock_info(conn, code, name, market):
    """Register a stock-master row from fetched info (name and
    market), filling in only what an existing row is missing."""
    conn.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)"
        " ON CONFLICT(code) DO UPDATE SET"
        " name = COALESCE(EXCLUDED.name, stocks.name),"
        " market = COALESCE(EXCLUDED.market, stocks.market)",
        (code, name, market),
    )


# ------------------------------------------------------------ holdings linkage
# A trade that names an account type moves the holding for
# (code, account_type) when it registers, and every such move is
# recorded in holding_events with the before/after state. Since
# Issue #130 (130a) cancelling a trade only marks it, new model and
# legacy alike, and deleting one is expressed through the new
# model's void + re-derivation (legacy-only keys are converted
# first; see _delete_legacy_trade). Trades without an account type
# (including every row from before this feature) never link.


def final_buy_status(status):
    """The status a buy is stored with: anything outside the shared
    vocabulary (including None) means the order has executed."""
    return status if status in TRADE_STATUSES else "約定済"


def derive_trade_status(order_shares, executed_shares, stored_status):
    """The display status of a trade, derived from the ordered and
    executed share counts (Issue #129, spec 3.1): the stored value
    is not the source of truth. Rows whose executed_shares is NULL
    (legacy data from before the column existed) keep their stored
    status, because no derivation is possible for them."""
    if executed_shares is None:
        return stored_status
    if executed_shares == 0:
        return "注文中"
    if order_shares is not None and executed_shares < order_shares:
        return "一部約定"
    return "約定済"


def _is_fully_executed(order_shares, executed_shares, stored_status):
    """Whether an order has no unexecuted remainder left to cancel
    (spec 3.7: a fully executed order cannot be cancelled). The
    judgement reuses derive_trade_status, so it follows the executed
    total rather than the stored status; for legacy rows whose
    executed_shares is NULL the derivation falls back to the stored
    status, which makes a stored 約定済 row fully executed."""
    return derive_trade_status(
        order_shares, executed_shares, stored_status) == "約定済"


def _effective_buy_executed(*, status, shares, executed_shares):
    """How many shares of a buy count as executed for linkage.

    An explicit executed_shares wins. Without one, the legacy
    convention stands: a buy stored as 約定済 executed in full,
    anything else executed nothing."""
    if executed_shares is not None:
        return executed_shares
    if final_buy_status(status) == "約定済" and shares:
        return shares
    return 0


def buy_linkage_applies(*, account_type, status, shares, avg_price,
                        executed_shares=None):
    """Whether registering a buy also moves the holding: the trade
    must name an account, have executed shares, and carry a price
    (the holding's average cannot be derived without one)."""
    return (
        account_type is not None
        and _effective_buy_executed(
            status=status, shares=shares,
            executed_shares=executed_shares) > 0
        and avg_price is not None
    )


# ------------------------------------------------- new-model linkage (129a)
# Issue #129: a trade that names an account type posts a delta event
# (kind buy/sell, event_date = the executed date, signed delta_shares,
# the trade's broker) to holding_events for the key
# (code, account_type, broker), and the holding is rebuilt from the
# event list through the derivation. A key that has no new-model
# events yet but does have a holdings row first gets a starting
# baseline event (the row's state, dated the day before the trade)
# so the derivation starts from the row's state.

_KEY_WHERE = (
    "code = %s AND account_type = %s AND broker IS NOT DISTINCT FROM %s"
)


def _holding_state(holding):
    """A holdings row as a (shares, avg_price) state tuple; a
    missing row is the empty state (0, None)."""
    if holding is None:
        return (0, None)
    return (holding["shares"], holding["avg_price"])


def _holding_row_key(conn, code, account_type, broker):
    return conn.execute(
        f"SELECT * FROM holdings WHERE {_KEY_WHERE}",
        (code, account_type, broker),
    ).fetchone()


def _has_new_model_events(conn, code, account_type, broker):
    row = conn.execute(
        "SELECT 1 AS x FROM holding_events"
        f" WHERE {_KEY_WHERE} AND event_date IS NOT NULL LIMIT 1",
        (code, account_type, broker),
    ).fetchone()
    return row is not None


def _has_legacy_events(conn, code, account_type, broker):
    """Whether the key still has legacy events (event_date NULL):
    such a key is converted to the new model before a baseline is
    placed on it (130c, same conversion as 130a/130b)."""
    row = conn.execute(
        "SELECT 1 AS x FROM holding_events"
        f" WHERE {_KEY_WHERE} AND event_date IS NULL LIMIT 1",
        (code, account_type, broker),
    ).fetchone()
    return row is not None


def _key_events(conn, code, account_type, broker, upto=None):
    sql = (
        "SELECT * FROM holding_events"
        f" WHERE {_KEY_WHERE} AND event_date IS NOT NULL"
    )
    params = [code, account_type, broker]
    if upto is not None:
        sql += " AND event_date <= %s"
        params.append(upto)
    sql += " ORDER BY id"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _derive_key_upto(conn, code, account_type, broker, upto):
    """(shares, avg_price) derived from the key's new-model events
    up to and including `upto` (same-day events already recorded
    count, in recording order)."""
    return derive_state(_key_events(conn, code, account_type, broker,
                                    upto=upto))


def _effective_baseline_shares(events, baseline):
    """A baseline's shares with its latest correction applied
    (the correction merge of the derivation, for one baseline).
    The shares half of _effective_baseline_state (defined with
    the legacy-deletion helpers below)."""
    return _effective_baseline_state(events, baseline)[0]


def _baseline_choice(conn, *, code, account_type, broker, event_date,
                     delta_shares, price):
    """The baseline-choice figures for a delta on `event_date`, or
    None when no choice is needed (spec 3.5 / 2.3): a choice is
    needed when the key has a baseline on or after the delta's
    date. shares_if_included is the current derived share count
    (the baseline absorbs the delta); shares_if_not_included is
    the count derived with the delta marked not_in_baseline, so
    it applies right after the first such baseline."""
    if account_type is None or event_date is None or not delta_shares:
        return None
    # Corrections carry no event_date of their own, so the choice
    # figures derive from the key's full event list, not the
    # date-filtered one _key_events returns.
    events = [dict(r) for r in conn.execute(
        "SELECT * FROM holding_events"
        f" WHERE {_KEY_WHERE} ORDER BY id",
        (code, account_type, broker)).fetchall()]
    baselines = [
        e for e in events
        if e.get("kind") == "baseline"
        and e.get("event_date") is not None
        and e["event_date"] >= event_date
        and e.get("voided_at") is None
    ]
    if not baselines:
        return None
    baseline = min(baselines,
                   key=lambda e: (e["event_date"], e.get("id") or 0))
    current = derive_state(events)[0]
    synthetic = {
        "id": max((e.get("id") or 0 for e in events), default=0) + 1,
        "kind": "buy" if delta_shares > 0 else "sell",
        "event_date": event_date,
        "delta_shares": delta_shares,
        "price": price,
        "not_in_baseline": True,
        "voided_at": None,
        "corrects_event_id": None,
    }
    not_included = derive_state(events + [synthetic])[0]
    return {
        "baseline_date": baseline["event_date"],
        "baseline_shares": _effective_baseline_shares(events, baseline),
        "shares_if_included": current,
        "shares_if_not_included": not_included,
    }


def _require_baseline_choice(conn, *, baseline_included, **kwargs):
    """Raise BaselineChoiceRequired when a baseline on or after
    the trade's date exists and the user has not chosen yet.
    Returns the choice figures (or None) so callers that proceed
    with a choice know the baseline scenario applied."""
    choice = _baseline_choice(conn, **kwargs)
    if choice is not None and baseline_included is None:
        raise BaselineChoiceRequired(choice)
    return choice


def _rebuild_key(conn, code, account_type, broker):
    """Rebuild one key's holdings row from its new-model events
    (the single-key counterpart of derivation.rebuild_holdings)."""
    shares, avg = derive_state(
        _key_events(conn, code, account_type, broker))
    if shares == 0:
        conn.execute(
            f"DELETE FROM holdings WHERE {_KEY_WHERE}",
            (code, account_type, broker),
        )
        return
    cur = conn.execute(
        "UPDATE holdings SET avg_price = %s, shares = %s"
        f" WHERE {_KEY_WHERE}",
        (avg, shares, code, account_type, broker),
    )
    if cur.rowcount == 0:
        conn.execute(
            "INSERT INTO holdings(code, account_type, broker,"
            " avg_price, shares) VALUES (%s, %s, %s, %s, %s)",
            (code, account_type, broker, avg, shares),
        )


def _ensure_starting_baseline(conn, *, code, account_type, broker,
                              on_date, holding):
    """Place the one-time starting baseline for a key that still
    lives only as a holdings row: the row's state, dated the day
    before the trade that first links under the new model. Keys
    that already have new-model events (or no holdings row) need
    no baseline."""
    if holding is None:
        return
    if _has_new_model_events(conn, code, account_type, broker):
        return
    conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, abs_shares,"
        " abs_avg_price)"
        " VALUES (%s,%s,%s,'baseline','manual',NULL,%s,%s,%s)",
        (code, account_type, broker, on_date - timedelta(days=1),
         holding["shares"], holding["avg_price"]),
    )


def _record_delta_event(conn, *, code, account_type, broker, kind,
                        source_type, source_id, delta_shares, price,
                        event_date, before, after,
                        not_in_baseline=False):
    conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, price, event_date,"
        " shares_before, shares_after, avg_price_before,"
        " avg_price_after, not_in_baseline)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (code, account_type, broker, kind, source_type, source_id,
         delta_shares, price, event_date,
         before[0], after[0], before[1], after[1], not_in_baseline),
    )


def _record_baseline_event(conn, *, code, account_type, broker,
                           shares, avg_price, event_date,
                           source_type="manual"):
    """Place a baseline event carrying the absolute state
    (shares, avg_price), dated `event_date` (the caller resolves
    the date, so the mark clearing in _place_baseline_on_key and
    this event always share one date). A 0-share baseline carries
    no average price (NULL), mirroring the derivation, which
    reads a 0-share baseline's average as None. The caller
    rebuilds the key afterwards."""
    conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, abs_shares,"
        " abs_avg_price)"
        " VALUES (%s,%s,%s,'baseline',%s,NULL,%s,%s,%s)",
        (code, account_type, broker, source_type,
         event_date, shares,
         avg_price if shares else None),
    )


def _place_baseline_on_key(conn, *, key, shares, avg_price,
                           event_date=None, source_type="manual"):
    """Place a baseline carrying the absolute state
    (shares, avg_price) on one key and re-derive its holding row:
    a legacy event list on the key is converted to the new model
    first, so the baseline sits on the converted deltas. Shared by
    direct registration (create_holding) and alignment
    (align_holding), the two 130c entry points that set a key's
    absolute state, and by the CSV import (131a), which passes its
    own baseline date and source_type "import".

    A baseline is the state at the end of its day (spec section
    2), so deltas dated on or before the baseline's date are
    included in it. A delta still marked not_in_baseline would
    otherwise be deferred by the derivation to this new baseline
    and applied right after it, double-counting a delta the
    stated absolute state already reflects. Clear the mark on the
    key's live (not voided) marked events dated on or before the
    baseline's date before placing the baseline; the events
    themselves (delta, date, price) stay as recorded history.
    Deltas dated after the baseline's date and voided events keep
    their mark."""
    on = event_date or datetime.now(JST).date()
    if _has_legacy_events(conn, *key):
        _convert_legacy_key(conn, key=key)
    conn.execute(
        "UPDATE holding_events SET not_in_baseline = FALSE"
        f" WHERE {_KEY_WHERE}"
        " AND voided_at IS NULL AND not_in_baseline"
        " AND event_date IS NOT NULL AND event_date <= %s",
        (*key, on),
    )
    _record_baseline_event(
        conn, code=key[0], account_type=key[1], broker=key[2],
        shares=shares, avg_price=avg_price, source_type=source_type,
        event_date=on)
    _rebuild_key(conn, *key)


def apply_import_baseline(conn, *, code, account_type, broker,
                          shares, avg_price, event_date):
    """Place one import row as a baseline on its key (spec 3.5):
    the row's absolute state (shares, avg_price) dated
    `event_date`, recorded with source_type "import". Returns the
    key's share count just before the baseline is placed (the
    holding row's count, or the count derived from the key's
    events when the key has no row), for the import summary's
    discrepancy report."""
    key = (code, account_type, broker)
    holding = _holding_row_key(conn, *key)
    if holding is not None:
        before_shares = holding["shares"]
    else:
        before_shares = derive_state(_key_events(conn, *key))[0]
    _place_baseline_on_key(
        conn, key=key, shares=shares, avg_price=avg_price,
        event_date=event_date, source_type="import")
    return before_shares


def _trade_delta_events(conn, source_type, source_id):
    """A trade's new-model delta events: the events it posted under
    the 129a model (event_date set, signed delta_shares). Legacy
    linkage events and their reversals carry no event_date, so a
    trade that only has those returns an empty list here and goes
    through the legacy deletion path (_delete_legacy_trade)."""
    return conn.execute(
        "SELECT * FROM holding_events WHERE source_type = %s"
        " AND source_id = %s AND event_date IS NOT NULL"
        " AND delta_shares IS NOT NULL ORDER BY id",
        (source_type, source_id),
    ).fetchall()


def _void_trade_delta_events(conn, source_type, source_id):
    """Void every new-model delta event of a trade (spec 3.2: a
    deletion is expressed as a void) and rebuild each affected key's
    holdings row from the remaining events. No ordering constraint
    applies: voiding one trade leaves later events of the same key
    standing, and keys are rebuilt per (code, account_type, broker),
    so other brokers' rows are never touched. Returns True when the
    trade had new-model delta events."""
    events = _trade_delta_events(conn, source_type, source_id)
    if not events:
        return False
    keys = []
    for event in events:
        if event["voided_at"] is None:
            conn.execute(
                "UPDATE holding_events SET voided_at = now()"
                " WHERE id = %s",
                (event["id"],),
            )
        key = (event["code"], event["account_type"], event["broker"])
        if key not in keys:
            keys.append(key)
    for code, account_type, broker in keys:
        _rebuild_key(conn, code, account_type, broker)
    return True


# --------------------------------------- legacy deletion (130a)
# Issue #130: deleting a trade that only has legacy linkage events
# (event_date NULL) is unified onto the new model. When the trade's
# key already lives under the new model behind a starting baseline,
# the baseline is corrected by the trade's share of it; otherwise
# the key's whole legacy event list is rewritten in place into
# new-model form. Either way the trade's own event ends up voided
# and the holding re-derived, exactly like a new-model deletion.


def _legacy_linkage_event(conn, source_type, source_id, kind):
    """A trade's legacy linkage event (event_date NULL), or None
    when the trade never linked under the legacy model."""
    return conn.execute(
        "SELECT * FROM holding_events WHERE source_type = %s"
        " AND source_id = %s AND kind = %s AND event_date IS NULL"
        " ORDER BY id LIMIT 1",
        (source_type, source_id, kind),
    ).fetchone()


def _jst_date(value):
    """The JST calendar date of a timestamp (a date passes through)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(JST)
        return value.date()
    return value


def _effective_baseline_state(events, baseline):
    """A baseline's (shares, avg_price) with its latest correction
    applied, mirroring the derivation's correction merge for one
    baseline (a voided baseline keeps its own values, as in
    _effective_baseline_shares)."""
    shares = baseline.get("abs_shares") or 0
    avg = baseline.get("abs_avg_price")
    baseline_id = baseline.get("id")
    voided_ids = {e.get("id") for e in events
                  if e.get("voided_at") is not None}
    if baseline_id in voided_ids:
        return shares, avg
    corrections = [
        e for e in events
        if e.get("kind") in ("correction", "baseline_correction")
        and e.get("voided_at") is None
        and e.get("corrects_event_id") == baseline_id
    ]
    if corrections:
        latest = max(corrections, key=lambda e: e.get("id") or 0)
        if latest.get("abs_shares") is not None:
            shares = latest["abs_shares"]
        if latest.get("abs_avg_price") is not None:
            avg = latest["abs_avg_price"]
    return shares, avg


def _starting_baseline(events):
    """The starting baseline of a key's new-model events, or None
    when the key has no baseline or no delta event at all.

    The detection mirrors derive_state: voided events do not
    exist, corrections are not standalone events (they merge into
    their target), a not_in_baseline delta dated before a baseline
    applies right after that baseline instead of disqualifying it,
    and an ordinary delta dated before a baseline is absorbed by
    it. So no delta dated before a baseline can disqualify it, and
    the baseline the derivation's current state builds on is the
    last one (by date, then id, as in the derivation's same-day
    choice): every later delta builds on it, and every earlier
    delta is absorbed by it or deferred to it."""
    effective = [
        e for e in events
        if e.get("voided_at") is None
        and e.get("kind") not in ("correction", "baseline_correction")
        and e.get("event_date") is not None
    ]
    deltas = [e for e in effective if e.get("delta_shares") is not None]
    if not deltas:
        return None
    baselines = [e for e in effective if e.get("kind") == "baseline"]
    if not baselines:
        return None
    return max(baselines,
               key=lambda e: (e["event_date"], e.get("id") or 0))


def _baseline_adjusted_state(events, baseline, event, kind, row):
    """The starting baseline's absolute state after removing a
    legacy trade's share from it (the figures _adjust_starting_
    baseline posts as a baseline_correction): a buy removes its
    shares and their cost (at the buy lot's average price), a sale
    adds its shares back at the baseline's unchanged average."""
    shares, avg = _effective_baseline_state(events, baseline)
    delta = abs(event["delta_shares"])
    if kind == "buy":
        new_shares = shares - delta
        if new_shares == 0:
            new_avg = None
        else:
            total = (
                Decimal(shares) * Decimal(str(avg))
                if avg is not None else Decimal(0)
            )
            if row["avg_price"] is not None:
                total -= Decimal(delta) * Decimal(str(row["avg_price"]))
            new_avg = total / Decimal(new_shares)
    else:
        new_shares = shares + delta
        new_avg = avg
    return new_shares, new_avg


def _adjust_starting_baseline(conn, *, key, baseline, events, event,
                              kind, row, source_type, source_id):
    """Subtract a legacy trade's share from the key's starting
    baseline by posting a baseline_correction against it: a buy
    removes its shares and their cost (at the buy lot's average
    price) from the baseline's absolute state, a sale adds its
    shares back at the baseline's unchanged average. The
    correction carries the baseline's own event_date so
    _key_events includes it (a NULL date would be filtered out)
    without moving the baseline in the derivation -- the
    correction merge replaces the baseline's event_date with the
    correction's, so a later date would re-date the baseline
    after the deltas that build on it and absorb them. Its
    delta_shares stays NULL."""
    code, account_type, broker = key
    new_shares, new_avg = _baseline_adjusted_state(
        events, baseline, event, kind, row)
    conn.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, abs_shares,"
        " abs_avg_price, corrects_event_id)"
        " VALUES (%s,%s,%s,'baseline_correction',%s,%s,%s,%s,%s,%s)",
        (code, account_type, broker, source_type, source_id,
         baseline["event_date"], new_shares, new_avg,
         baseline["id"]),
    )


def _trade_row_for_event(conn, event):
    """The trade record behind a legacy linkage event, or None
    when the record is already gone."""
    table = {"buy_lot": "buy_lots", "sale": "sales"}.get(
        event["source_type"])
    if table is None:
        return None
    return conn.execute(
        f"SELECT * FROM {table} WHERE id = %s",
        (event["source_id"],),
    ).fetchone()


def _converted_event_plan(conn, event):
    """How one legacy event rewrites into new-model form, as
    (event_date, price, as_baseline): a trade's linkage event
    becomes a delta dated by the trade's executed date (the
    event's own JST recording date when the trade carries none)
    priced from the trade record; any other event with a positive
    delta becomes a delta whose price is restored from its
    recorded before/after totals; anything else becomes a
    baseline holding its recorded after state."""
    if event["kind"] in ("buy", "sell") \
            and event["source_type"] in ("buy_lot", "sale"):
        trade = _trade_row_for_event(conn, event)
        event_date = None
        price = None
        if trade is not None:
            event_date = trade["executed_date"]
            if event["kind"] == "buy":
                price = trade["avg_price"]
            else:
                price = trade["sell_price"]
        if event_date is None:
            event_date = _jst_date(event["created_at"])
        if price is None and event["kind"] == "buy":
            price = event["avg_price_after"]
        return event_date, price, False
    event_date = _jst_date(event["created_at"])
    delta = event["delta_shares"] or 0
    if delta > 0:
        if event["avg_price_after"] is None:
            return event_date, None, False
        before_total = (
            Decimal(event["shares_before"])
            * Decimal(str(event["avg_price_before"]))
            if event["avg_price_before"] is not None else Decimal(0)
        )
        after_total = (
            Decimal(event["shares_after"])
            * Decimal(str(event["avg_price_after"]))
        )
        price = (after_total - before_total) / Decimal(delta)
        return event_date, price, False
    return event_date, None, True


def _convert_legacy_key(conn, *, key, source_type=None, source_id=None):
    """Rewrite a key's legacy events in place into new-model form
    (the rows themselves are kept; only their new-model columns
    are filled in), void the events the legacy reversals undid,
    then void the deleted trade's events (only when source_type /
    source_id name one) and re-derive the key.
    A legacy chain that starts from a non-empty holding first
    gains a starting baseline holding that recorded before state,
    dated the day before the chain's first event, so the
    derivation starts where the legacy chain started."""
    code, account_type, broker = key
    legacy = [dict(r) for r in conn.execute(
        "SELECT * FROM holding_events"
        f" WHERE {_KEY_WHERE} AND event_date IS NULL ORDER BY id",
        (code, account_type, broker)).fetchall()]
    if not legacy:
        return
    plans = {e["id"]: _converted_event_plan(conn, e) for e in legacy}
    first = legacy[0]
    if first["shares_before"]:
        conn.execute(
            "INSERT INTO holding_events(code, account_type, broker,"
            " kind, source_type, source_id, event_date, abs_shares,"
            " abs_avg_price)"
            " VALUES (%s,%s,%s,'baseline','manual',NULL,%s,%s,%s)",
            (code, account_type, broker,
             plans[first["id"]][0] - timedelta(days=1),
             first["shares_before"], first["avg_price_before"]),
        )
    void_ids = []
    for event in legacy:
        if event["reverses_event_id"] is not None:
            # A legacy reversal is not itself converted: it voids
            # the converted event it pointed at.
            void_ids.append(event["reverses_event_id"])
            continue
        event_date, price, as_baseline = plans[event["id"]]
        if as_baseline:
            conn.execute(
                "UPDATE holding_events SET kind = 'baseline',"
                " event_date = %s, delta_shares = NULL, price = NULL,"
                " abs_shares = %s, abs_avg_price = %s WHERE id = %s",
                (event_date, event["shares_after"],
                 event["avg_price_after"], event["id"]),
            )
        else:
            conn.execute(
                "UPDATE holding_events SET event_date = %s,"
                " price = %s WHERE id = %s",
                (event_date, price, event["id"]),
            )
    for target_id in void_ids:
        conn.execute(
            "UPDATE holding_events SET voided_at = now() WHERE id = %s",
            (target_id,),
        )
    if source_type is not None:
        _void_trade_delta_events(conn, source_type, source_id)
    _rebuild_key(conn, code, account_type, broker)


def _delete_legacy_trade(conn, *, source_type, source_id, kind, row):
    """Bring a legacy-only trade's deletion onto the new model.

    A trade with no legacy linkage event never touched holdings,
    so nothing happens here. When the trade's key already has a
    starting baseline (the key moved to the new model and the
    legacy trade's effect is folded into that baseline), the
    baseline is corrected by the trade's share -- unless the
    legacy rollback already undid the trade, in which case its
    effect is not in the baseline either and only the record
    goes. Otherwise the key's legacy events are converted and the
    trade voided through the derivation. Only the trade's own
    key is ever touched."""
    event = _legacy_linkage_event(conn, source_type, source_id, kind)
    if event is None:
        return
    key = (event["code"], event["account_type"], event["broker"])
    events = _key_events(conn, *key)
    baseline = _starting_baseline(events)
    if baseline is not None:
        reversed_row = conn.execute(
            "SELECT 1 AS x FROM holding_events"
            " WHERE reverses_event_id = %s LIMIT 1",
            (event["id"],),
        ).fetchone()
        if reversed_row is None:
            _adjust_starting_baseline(
                conn, key=key, baseline=baseline, events=events,
                event=event, kind=kind, row=row,
                source_type=source_type, source_id=source_id)
        _rebuild_key(conn, *key)
        return
    _convert_legacy_key(
        conn, key=key, source_type=source_type, source_id=source_id)


def _validate_broker(conn, broker):
    """A named broker must be registered in the brokers master."""
    if broker is None:
        return
    row = conn.execute(
        "SELECT 1 AS x FROM brokers WHERE name = %s", (broker,)
    ).fetchone()
    if row is None:
        raise LinkageError(
            f"証券会社「{broker}」は登録されていません"
        )


def _validate_execution(*, order_shares, executed_shares,
                        executed_date):
    """Registration-time checks shared by buys and sales (spec
    3.1): executed shares may not exceed the order, and the
    executed date may not be in the future (JST)."""
    if executed_shares is not None and order_shares is not None \
            and executed_shares > order_shares:
        raise LinkageError("約定株数が注文株数を超えています")
    if executed_date is not None \
            and executed_date > datetime.now(JST).date():
        raise LinkageError("約定日が未来日のため登録できません")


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


def get_holding(conn, holding_id):
    """One holding row by id, with the stock name joined in."""
    return conn.execute(
        "SELECT h.*, s.name AS name FROM holdings h"
        " JOIN stocks s ON s.code = h.code WHERE h.id = %s",
        (holding_id,),
    ).fetchone()


def create_holding(conn, *, code, account_type, avg_price, shares):
    """Register a holding directly (the cover for initial
    registration and for trades that left no history). Since 130c
    the registration is recorded as a baseline event dated today
    carrying the registered absolute values (source_type
    "manual"), after any legacy event list of the key is converted
    to the new model; the holding row itself is re-derived, so
    registering over an existing key replaces it with the
    registered values instead of summing. Returns the re-derived
    holding row, or None when the registered state is 0 shares
    (no holding row remains). The caller has already made sure
    the stock master knows the code."""
    key = (code, account_type, None)
    _place_baseline_on_key(
        conn, key=key, shares=shares, avg_price=avg_price)
    return _holding_row_key(conn, *key)


def align_holding(conn, holding_id, *, shares, avg_price):
    """Align a holding to the actual state (spec 3.4): place a
    baseline event dated today (JST) carrying the given absolute
    values on the holding's key (code, account_type, broker) and
    re-derive the holding. A legacy event list on the key is
    converted to the new model first, so the baseline sits on the
    converted deltas and later deletions of those trades cannot
    correct the baseline away. Aligning to 0 shares removes the
    holding row (the baseline's average price is stored as NULL).
    Returns 'not_found' or 'ok'."""
    row = conn.execute(
        "SELECT * FROM holdings WHERE id = %s", (holding_id,)
    ).fetchone()
    if row is None:
        return "not_found"
    key = (row["code"], row["account_type"], row["broker"])
    _place_baseline_on_key(
        conn, key=key, shares=shares, avg_price=avg_price)
    return "ok"


def list_holding_events(conn, code, account_type, broker=None):
    """The holding's events, newest first. Events belong to the
    (code, account_type, broker) key, not to a row id: a holding
    deleted and re-registered keeps its history under the same key."""
    return conn.execute(
        "SELECT * FROM holding_events"
        f" WHERE {_KEY_WHERE} ORDER BY id DESC",
        (code, account_type, broker),
    ).fetchall()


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


# ------------------------------------------------------------ holdings CSV import
# The bulk counterpart of the manual add: a broker holdings CSV is
# mapped onto holdings columns (each item named by header text or by
# 1-based column number) and applied row by row in one of three
# modes. Creations and changes are recorded as holding_events with
# kind / source_type "import", so an import sits on the same ledger
# as every other change on the same ledger.


class ImportFormatError(Exception):
    """The uploaded file cannot be imported at all (the caller
    turns this into a 422 and nothing is imported)."""


class ImportRowError(Exception):
    """One CSV row cannot be imported; the row is reported in the
    result's failures and the remaining rows still go through."""


#: The items a CSV column can be mapped onto, in form-field order.
IMPORT_FIELDS = (
    "code", "account_type", "avg_price", "shares",
)

_IMPORT_INT_FIELDS = (
    ("shares", "株数"),
)


def decode_import_text(raw):
    """Decode an uploaded CSV: UTF-8 (BOM tolerated) first, then
    Shift_JIS (cp932, what Japanese brokers and Excel produce).
    Returns None when neither encoding can read the bytes."""
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def resolve_import_rows(text, mapping):
    """Resolve the column mapping against the CSV text.

    `mapping` maps item names (IMPORT_FIELDS) to a header name or a
    1-based column number, per item; the two styles may be mixed.
    When any item names a header, the first row is the header row.
    Returns [(row_number, cells)] for the data rows, where cells
    maps each mapped item to its raw string (None when the row is
    shorter than the column). Row numbers are 1-based physical line
    numbers (the header row is row 1); blank lines are ignored.
    Raises ImportFormatError for file-level problems.
    """
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = []
    for row in reader:
        if any(cell.strip() for cell in row):
            rows.append((reader.line_num, row))
    if not rows:
        raise ImportFormatError("CSVにデータがありません")
    has_header = any(not spec.isdigit() for spec in mapping.values())
    header = None
    data_rows = rows
    if has_header:
        header = [cell.strip() for cell in rows[0][1]]
        data_rows = rows[1:]
    width = len(rows[0][1])
    index = {}
    for field, spec in mapping.items():
        if spec.isdigit():
            column = int(spec)
            if column < 1 or column > width:
                raise ImportFormatError(
                    f"{field} の列番号 {column} が範囲外です"
                )
            index[field] = column - 1
        elif spec in header:
            index[field] = header.index(spec)
        else:
            raise ImportFormatError(
                f"ヘッダに「{spec}」という列がありません"
            )
    return [
        (number, {field: (row[i] if i < len(row) else None)
                   for field, i in index.items()})
        for number, row in data_rows
    ]


def parse_import_row(cells):
    """Turn one row's raw cells into typed values.

    The result carries only the mapped items (plus code and
    account_type, which always resolve: an unmapped or empty
    account means 特定, and a named account outside the allowlist
    (ACCOUNT_TYPES) is a row error. Numbers may carry comma
    separators.
    avg_price comes back as a Decimal so the baseline's absolute
    average price stays exact. Raises ImportRowError with the
    reason when the row cannot be imported.
    """
    code = (cells.get("code") or "").strip().upper()
    if not code:
        raise ImportRowError("銘柄コードが空です")
    values = {"code": code}
    account = (cells.get("account_type") or "").strip() or "特定"
    if account not in ACCOUNT_TYPES:
        raise ImportRowError(
            "口座が不正です（"
            + "・".join(ACCOUNT_TYPES)
            + f"のいずれか）: {account}"
        )
    values["account_type"] = account
    if "avg_price" in cells:
        cell = (cells["avg_price"] or "").replace(",", "").strip()
        try:
            price = Decimal(cell)
        except InvalidOperation:
            raise ImportRowError("平均取得単価が数値として解釈できません")
        if not price.is_finite():
            raise ImportRowError("平均取得単価が数値として解釈できません")
        if price < 0:
            raise ImportRowError("平均取得単価が負の値です")
        values["avg_price"] = price
    for field, label in _IMPORT_INT_FIELDS:
        if field not in cells:
            continue
        cell = (cells[field] or "").replace(",", "").strip()
        try:
            number = int(cell)
        except ValueError:
            raise ImportRowError(f"{label}が数値として解釈できません")
        if number < 0:
            raise ImportRowError(f"{label}が負の値です")
        values[field] = number
    return values


def list_candidate_rows(conn):
    """Purchase candidates with their latest daily snapshot.

    A candidate registered before any batch fetch has no snapshot
    yet (registration itself writes none, Issue #137); its latest
    price point stands in for the close price and the fetch date.
    """
    return conn.execute(
        """
        SELECT c.code, c.added_at, c.policy, c.memo, c.target_price, s.name,
               COALESCE(snap.snap_date, pp.captured_date) AS snap_date,
               COALESCE(snap.close_price, pp.price) AS close_price,
               snap.prev_close,
               snap.dividend_forecast, snap.dividend_yield, snap.per, snap.pbr
        FROM candidates c
        LEFT JOIN stocks s ON s.code = c.code
        LEFT JOIN LATERAL (
            SELECT * FROM daily_snapshots d
            WHERE d.code = c.code ORDER BY d.snap_date DESC LIMIT 1
        ) snap ON true
        LEFT JOIN LATERAL (
            SELECT price, captured_at::date AS captured_date
            FROM price_points p
            WHERE p.code = c.code ORDER BY p.captured_at DESC LIMIT 1
        ) pp ON true
        ORDER BY c.added_at, c.code
        """
    ).fetchall()


def candidate_exists(conn, code):
    return (
        conn.execute(
            "SELECT 1 FROM candidates WHERE code = %s", (code,)
        ).fetchone()
        is not None
    )


def register_candidate(conn, code, market, name):
    conn.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)"
        " ON CONFLICT(code) DO UPDATE SET"
        " name = COALESCE(EXCLUDED.name, stocks.name),"
        " market = COALESCE(EXCLUDED.market, stocks.market)",
        (code, name, market),
    )
    conn.execute(
        "INSERT INTO candidates(code) VALUES (%s)"
        " ON CONFLICT(code) DO NOTHING",
        (code,),
    )


def delete_candidate(conn, code):
    cur = conn.execute("DELETE FROM candidates WHERE code = %s", (code,))
    return cur.rowcount > 0


def update_candidate(conn, code, **fields):
    """Partial update: only the fields present in `fields` are updated.

    Fields omitted by the caller keep their stored value; a field
    explicitly set to None is cleared. An empty update only checks
    that the row exists (so PUT {} keeps the row unchanged).
    """
    fields = {k: v for k, v in fields.items()
              if k in ("policy", "memo", "target_price")}
    if not fields:
        row = conn.execute(
            "SELECT 1 FROM candidates WHERE code = %s", (code,)
        ).fetchone()
        return row is not None
    sets = [f"{key} = %s" for key in fields]
    params = list(fields.values())
    params.append(code)
    cur = conn.execute(
        f"UPDATE candidates SET {', '.join(sets)} WHERE code = %s",
        tuple(params),
    )
    return cur.rowcount > 0


def candidates_at_target(conn):
    """Candidates whose latest close has reached their target price."""
    return conn.execute(
        """
        SELECT c.code, s.name, c.target_price,
               COALESCE(snap.close_price, pp.price) AS close_price
        FROM candidates c
        LEFT JOIN stocks s ON s.code = c.code
        LEFT JOIN LATERAL (
            SELECT * FROM daily_snapshots d
            WHERE d.code = c.code ORDER BY d.snap_date DESC LIMIT 1
        ) snap ON true
        LEFT JOIN LATERAL (
            SELECT price FROM price_points p
            WHERE p.code = c.code ORDER BY p.captured_at DESC LIMIT 1
        ) pp ON true
        WHERE c.target_price IS NOT NULL
          AND COALESCE(snap.close_price, pp.price) <= c.target_price
        ORDER BY c.code
        """
    ).fetchall()


def update_benefit(conn, code, **fields):
    """Partial update: only the fields present in `fields` are updated.

    Fields omitted by the caller keep their stored value; a field
    explicitly set to None is cleared. An empty update only checks
    that the row exists (so PUT {} keeps the row unchanged).
    """
    fields = {k: v for k, v in fields.items() if k in (
        "benefit_value", "benefit_desc", "judgment_on",
        "judgment_note", "funding_target", "policy",
    )}
    if not fields:
        row = conn.execute(
            "SELECT 1 FROM dividend_benefits WHERE code = %s", (code,)
        ).fetchone()
        return row is not None
    sets = []
    params = []
    for key, value in fields.items():
        if key == "funding_target":
            value = True if value else None
        sets.append(f"{key} = %s")
        params.append(value)
    params.append(code)
    cur = conn.execute(
        f"UPDATE dividend_benefits SET {', '.join(sets)} WHERE code = %s",
        tuple(params),
    )
    return cur.rowcount > 0


BENEFIT_MEMO_FIELDS = (
    "shareholder_no", "deadline_1", "deadline_2", "delivery_waiting",
    "status", "form_arrival_1", "form_arrival_2",
    "item_arrival_1", "item_arrival_2",
)

_BENEFIT_MEMO_SELECT = (
    "m.shareholder_no, m.deadline_1, m.deadline_2,"
    " COALESCE(m.delivery_waiting, FALSE) AS delivery_waiting,"
    " m.status, m.form_arrival_1, m.form_arrival_2,"
    " m.item_arrival_1, m.item_arrival_2"
)


def list_benefit_memo_rows(conn):
    """Benefit memos for the display targets.

    A stock is a target only when its dividend master row carries a
    benefit (benefit_value > 0 or a non-empty benefit_desc) and the
    stock is currently held. Targets without a memo yet come back
    with null memo fields (delivery_waiting falls back to false).
    """
    return conn.execute(
        f"""
        SELECT d.code, s.name, {_BENEFIT_MEMO_SELECT}
        FROM dividend_benefits d
        JOIN stocks s ON s.code = d.code
        LEFT JOIN benefit_memos m ON m.code = d.code
        WHERE (d.benefit_value > 0 OR COALESCE(d.benefit_desc, '') <> '')
          AND EXISTS (
              SELECT 1 FROM holdings h WHERE h.code = d.code
          )
        ORDER BY d.code
        """
    ).fetchall()


def benefit_deadline_alerts(conn, alert_days, today=None):
    """Benefit deadlines due within `alert_days` days.

    Judged over the benefit-memo display targets (the same rows
    list_benefit_memo_rows returns). deadline_1 and deadline_2 are
    judged independently: a deadline whose remaining days
    (deadline - today, in JST) are at or below the threshold alerts,
    including ones already past. Unset deadlines never alert. The
    result is ordered by deadline ascending.
    """
    if today is None:
        today = datetime.now(JST).date()
    alerts = []
    for r in list_benefit_memo_rows(conn):
        for field, label in (("deadline_1", "期限"), ("deadline_2", "期限2")):
            deadline = r[field]
            if deadline is None:
                continue
            remaining = (deadline - today).days
            if remaining <= alert_days:
                alerts.append(dict(
                    code=r["code"], name=r["name"], which=label,
                    deadline=deadline, remaining_days=remaining,
                ))
    alerts.sort(key=lambda a: a["deadline"])
    return alerts


def normalize_industry(raw):
    """The industry name a fetched value groups under.

    A code whose industry has not been fetched yet (None) groups
    under 「未分類」. Known fetched variants are unified to the
    official TSE name through INDUSTRY_ALIASES, so codes carrying
    different spellings of the same industry merge; any other value
    is used as-is.
    """
    if raw is None:
        return UNCLASSIFIED_INDUSTRY
    return INDUSTRY_ALIASES.get(raw, raw)


def industry_breakdown(conn):
    """Holdings grouped by industry, for the summary stacked bar chart.

    One row per industry as a dict with keys "industry", "value",
    "count" and "stocks": value is the sum over holding rows of
    latest price x shares, count is the number of holding rows
    (code x account type), and stocks is one dict per holding row
    with keys "code", "name", "value" and "account_type" (that
    row's latest price x shares; 0 when no price has been
    fetched). Rows of the same code sit next to each other: codes
    are ordered by their total value (the sum of the code's rows)
    descending, and rows inside one code are ordered by their own
    value descending, so the chart can stack one segment per
    holding row. The latest price is the newest price_points row,
    the same source the dashboard treats as the current price.
    Industry names are normalized first (see normalize_industry),
    so variant spellings merge into the official name; a code with
    no fetched price contributes 0 to the value and still counts
    as one holding row. Rows are ordered by value descending so
    the largest industry comes first.
    """
    rows = conn.execute(
        """
        WITH latest AS (
          SELECT DISTINCT ON (code) code, price
          FROM price_points ORDER BY code, captured_at DESC
        )
        SELECT s.code AS code,
               s.name AS name,
               s.industry AS industry,
               h.account_type AS account_type,
               h.shares AS shares,
               l.price AS price
        FROM holdings h
        JOIN stocks s ON s.code = h.code
        LEFT JOIN latest l ON l.code = h.code
        """
    ).fetchall()
    groups = {}
    for r in rows:
        name = normalize_industry(r["industry"])
        price = float(r["price"]) if r["price"] is not None else 0.0
        value = price * r["shares"]
        group = groups.setdefault(
            name, dict(industry=name, value=0.0, count=0, stocks=[])
        )
        group["value"] += value
        group["count"] += 1
        group["stocks"].append(
            dict(code=r["code"], name=r["name"], value=value,
                 account_type=r["account_type"])
        )
    result = list(groups.values())
    for group in result:
        code_totals = {}
        for s in group["stocks"]:
            code_totals[s["code"]] = code_totals.get(s["code"], 0.0) + s["value"]

        def row_order(stock):
            # Codes first, by their total value descending (code
            # ascending breaks ties); then the rows of one code by
            # their own value descending (account type ascending
            # breaks ties), so rows of one code stay together.
            return (-code_totals[stock["code"]], stock["code"],
                    -stock["value"], stock["account_type"])

        group["stocks"].sort(key=row_order)
    result.sort(key=lambda d: (-d["value"], d["industry"]))
    return result


def industry_shades(base_color, count):
    """A deterministic shade sequence derived from one base color.

    Returns ``count`` hex colors for the segments of one industry's
    bar: the first color is ``base_color`` itself (the darkest, for
    the largest segment) and each following color is strictly
    lighter than the previous one (HLS lightness increases
    monotonically toward a fixed ceiling, so the sequence does not
    depend on ``count`` for its first color). ``count`` of 0
    returns an empty list.
    """
    if count <= 0:
        return []
    shades = [base_color]
    r, g, b = (int(base_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    hue, lightness, saturation = colorsys.rgb_to_hls(r, g, b)
    ceiling = 0.88 if lightness < 0.88 else 0.97
    for i in range(1, count):
        step_lightness = lightness + (ceiling - lightness) * i / count
        sr, sg, sb = colorsys.hls_to_rgb(hue, step_lightness, saturation)
        shades.append(
            "#%02x%02x%02x" % (
                round(sr * 255), round(sg * 255), round(sb * 255)
            )
        )
    return shades


def industry_colors(industries):
    """Fixed colors for industry names, parallel to the input.

    The color is decided by the industry's position in the canonical
    order -- the TSE 33 in official order, then 「REIT」 in its fixed
    slot, then any other values outside the list sorted by name, and
    「未分類」 last -- cycling the DESIGN.md palette by position.
    Positions do not depend on which industries are held, so an
    industry keeps its color no matter how the portfolio changes.
    """
    unlisted = sorted(
        name
        for name in set(industries)
        if name not in TSE_INDUSTRIES
        and name not in (REIT_INDUSTRY, UNCLASSIFIED_INDUSTRY)
    )

    def position(name):
        if name in TSE_INDUSTRIES:
            return TSE_INDUSTRIES.index(name)
        if name == REIT_INDUSTRY:
            return len(TSE_INDUSTRIES)
        if name == UNCLASSIFIED_INDUSTRY:
            return len(TSE_INDUSTRIES) + 1 + len(unlisted)
        return len(TSE_INDUSTRIES) + 1 + unlisted.index(name)

    return [
        INDUSTRY_PALETTE[position(name) % len(INDUSTRY_PALETTE)]
        for name in industries
    ]


def get_benefit_memo_row(conn, code):
    """One stock with its memo (if any), regardless of the display rule."""
    return conn.execute(
        f"""
        SELECT s.code, s.name, {_BENEFIT_MEMO_SELECT}
        FROM stocks s
        LEFT JOIN benefit_memos m ON m.code = s.code
        WHERE s.code = %s
        """,
        (code,),
    ).fetchone()


def upsert_benefit_memo(conn, code, **fields):
    """Create or partially update the memo for a stock.

    Only the fields present in `fields` are written: omitted fields
    keep their stored value, a field explicitly set to None is
    cleared. Returns False when the code is not in the stock master
    (the caller turns that into a 404). The memo is keyed on the
    stock alone, so a stock outside the display rule can still hold
    a memo; it just never shows on the list.
    """
    stock = conn.execute(
        "SELECT 1 FROM stocks WHERE code = %s", (code,)
    ).fetchone()
    if stock is None:
        return False
    fields = {k: v for k, v in fields.items()
              if k in BENEFIT_MEMO_FIELDS}
    # delivery_waiting is NOT NULL: an explicit null means "clear",
    # which for a flag is false.
    if fields.get("delivery_waiting", True) is None:
        fields["delivery_waiting"] = False
    if not fields:
        conn.execute(
            "INSERT INTO benefit_memos(code) VALUES (%s)"
            " ON CONFLICT(code) DO NOTHING",
            (code,),
        )
        return True
    cols = list(fields)
    conn.execute(
        f"INSERT INTO benefit_memos(code, {', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * (len(cols) + 1))})"
        " ON CONFLICT(code) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols),
        (code, *fields.values()),
    )
    return True


# ------------------------------------------------------------- brokers
# The brokers master (Issue #135a): names are the primary key, and the
# same name string is carried on holdings / buy_lots / sales /
# holding_events rows, so a rename must propagate to all four tables
# in the caller's transaction.

BROKER_REFERENCE_TABLES = (
    "holdings", "buy_lots", "sales", "holding_events",
)

BROKER_REFERENCE_LABELS = {
    "holdings": "保有",
    "buy_lots": "買い履歴",
    "sales": "売り履歴",
    "holding_events": "保有イベント",
}


def broker_reference_counts(conn, name):
    """How many rows in each referencing table use this broker."""
    return {
        table: conn.execute(
            f"SELECT count(*) AS n FROM {table} WHERE broker = %s",
            (name,),
        ).fetchone()["n"]
        for table in BROKER_REFERENCE_TABLES
    }


def _nonzero_broker_references(counts):
    """(table, count) pairs with at least one reference, in table order."""
    return [
        (table, counts[table])
        for table in BROKER_REFERENCE_TABLES
        if counts[table]
    ]


def broker_reference_summary(counts):
    """Non-zero reference counts as text, e.g. 「保有（holdings）2件」."""
    return "、".join(
        f"{BROKER_REFERENCE_LABELS[table]}（{table}）{count}件"
        for table, count in _nonzero_broker_references(counts)
    )


def list_brokers(conn):
    """All registered brokers in name order, with reference counts."""
    rows = conn.execute(
        "SELECT name FROM brokers ORDER BY name"
    ).fetchall()
    brokers = []
    for r in rows:
        counts = broker_reference_counts(conn, r["name"])
        brokers.append(dict(
            name=r["name"],
            references=counts,
            reference_total=sum(counts.values()),
            usage_text="、".join(
                f"{BROKER_REFERENCE_LABELS[table]} {count}件"
                for table, count in _nonzero_broker_references(counts)
            ),
        ))
    return brokers


def broker_exists(conn, name):
    row = conn.execute(
        "SELECT 1 AS x FROM brokers WHERE name = %s", (name,)
    ).fetchone()
    return row is not None


def create_broker(conn, name):
    conn.execute("INSERT INTO brokers(name) VALUES (%s)", (name,))


def rename_broker(conn, old_name, new_name):
    """Rename a broker and propagate the new name to every table
    that carries it. Returns False when the broker is not registered."""
    cur = conn.execute(
        "UPDATE brokers SET name = %s WHERE name = %s",
        (new_name, old_name),
    )
    if cur.rowcount == 0:
        return False
    for table in BROKER_REFERENCE_TABLES:
        conn.execute(
            f"UPDATE {table} SET broker = %s WHERE broker = %s",
            (new_name, old_name),
        )
    return True


def delete_broker(conn, name):
    """Delete a broker row. Returns False when it is not registered;
    the caller checks reference counts first."""
    cur = conn.execute(
        "DELETE FROM brokers WHERE name = %s", (name,)
    )
    return cur.rowcount > 0
