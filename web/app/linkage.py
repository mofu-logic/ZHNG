"""売買と保有の連動・基点のサービス層。

services.py から切り出した中核節（Issue #181 単位5）。
振る舞いは変えない（純粋な移動）。

db.py と config.py にのみ依存する services.py の方針を引き継ぎ、
このモジュールは derivation.py と config.py にのみ依存し、
他のサービス層モジュールに依存しない（循環 import を作らない）。
関数は接続済みの conn を受け取り、呼び出し側がコミットする。
"""

from datetime import datetime, timedelta
from decimal import Decimal

from app.config import (
    JST,
    TRADE_STATUSES,
)
from app.derivation import derive_state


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
