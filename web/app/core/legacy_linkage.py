"""旧モデルの連動の変換・削除のサービス層。

linkage.py から legacy deletion 節（Issue #130a）を切り出した
モジュール（Issue #199）。振る舞いは変えない（純粋な移動）。

新モデルの連動・保有状態は app.core.linkage が持ち、このモジュールは
app.core.linkage の共有ヘルパー（_KEY_WHERE／_key_events／_rebuild_key／
_void_trade_delta_events／_effective_baseline_state）にのみ依存する
一方向の依存とする。_convert_legacy_key の呼び出し側である
基点配置（_place_baseline_on_key）は上位の
app.core.baseline_placement に置き、そちらがこのモジュールと
app.core.linkage の双方に依存する形としたため、逆向きの依存はない。

関数は接続済みの conn を受け取り、呼び出し側がコミットする。
"""

from datetime import datetime, timedelta
from decimal import Decimal

from app.config import JST
from app.core.linkage import (
    _KEY_WHERE,
    _effective_baseline_state,
    _key_events,
    _rebuild_key,
    _void_trade_delta_events,
)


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
