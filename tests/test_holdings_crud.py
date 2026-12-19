"""Holdings create (130c: as a baseline) and the event history.

Domain rules under test (the manual counterpart of the trade
linkage in test_holdings_linkage.py):

- POST /api/v1/holdings registers a holding directly — the cover
  for initial registration and for trades that left no history.
  (130c) The registration is a baseline: when a holding already
  exists for the same (code, account_type) the baseline replaces
  it with the registered absolute values instead of answering
  409. A code the stock master does not know yet is resolved
  first from the accumulated master data (existing stocks ->
  J-Quants master -> quotation master, the same stock
  resolution as purchase-candidate registration and linked
  buys); when the resolution fails the answer is 502 and
  nothing is created. Missing or invalid shares / avg_price /
  account_type / code is a 422.
- (130c) A manual registration is recorded in holding_events as
  a baseline event (kind "baseline", abs_shares / abs_avg_price
  carrying the registered values, event_date today) after any
  legacy event list of the key is converted to the new model.
  The detailed contract lives in test_holding_align_130c.py.
- (130c) DELETE /api/v1/holdings/{id} is abolished: holdings
  are zeroed through "実績に合わせる" (align to 0 shares), so
  the endpoint no longer exists and answers 404 for any id.
- GET /api/v1/holdings/{id}/events returns the events of that
  holding's (code, account_type), newest first: kind, source,
  share and average-price before/after, the reversal reference
  and the timestamp. An unknown id is a 404.
- The dashboard (GET /) offers an add button with a modal
  (code, account type, average price, shares, lent and ordered
  shares) and, per row, a history button that shows the row's
  events in a modal via the events API. (130c: the per-row
  delete button is abolished; the align button is pinned in
  test_holding_align_130c.py.)

Naming pinned here, as the natural extension of the linkage
events (kind buy/sell/cancel, source_type buy_lot/sale):
manual operations use source_type "manual", and (130c) a manual
registration is a baseline event, like an import baseline.
"""
import datetime

import pytest
from conftest import seed_stock_holding

from app.config import JST
from test_fetch import make_fake_client
from test_parse import JP_PAGE

from app import main

_TITLE = "<html><head><title>テスト候補(株)【7777】：株価・株式情報 - Yahoo!ファイナンス</title></head>"
UNKNOWN_CODE_PAGE = JP_PAGE.replace("<html>", _TITLE, 1)


def _named_fake_client():
    base = make_fake_client()

    class NamedClient(base):
        async def get(self, url):
            r = await super().get(url)
            if "/7777." in url and r.status_code == 200:
                return type(r)(200, UNKNOWN_CODE_PAGE)
            return r

    return NamedClient


def _events(db):
    return db.execute(
        "SELECT * FROM holding_events ORDER BY id"
    ).fetchall()


def _holding(db, code="9999", account_type="特定", broker=None):
    # broker=None は証券会社を問わない（従来の呼び出し用）。
    # キーを固定したい検証では broker=BROKER を明示する。
    if broker is None:
        return db.execute(
            "SELECT * FROM holdings WHERE code = %s AND account_type = %s",
            (code, account_type),
        ).fetchone()
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker = %s",
        (code, account_type, broker),
    ).fetchone()


def _seed_stock_only(db, code="9999"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, 'テスト銘柄', '東証')",
        (code,),
    )
    db.commit()


BROKER = "テスト証券"


def _seed_broker(db, name=BROKER):
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def _set_seeded_holding_broker(db):
    # seed_stock_holding の既存保有（証券会社なし）を、追加・売却と
    # 同じ証券会社キーに揃える（#520 レビュー往復1回目）。
    _seed_broker(db)
    db.execute("UPDATE holdings SET broker = %s", (BROKER,))
    db.commit()


def _add(client, db, **over):
    # Issue #520: 手動追加は登録済み証券会社の指定が必須。
    _seed_broker(db)
    payload = {
        "code": "9999",
        "broker": BROKER,
        "account_type": "特定",
        "avg_price": 800,
        "shares": 100,
    }
    payload.update(over)
    return client.post("/api/v1/holdings", json=payload)


def _buy(client, **over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "avg_price": 1000,
        "shares": 50,
        "purchase_date": "2026-11-20",
        "status": "約定済",
        "account_type": "特定",
    }
    payload.update(over)
    return client.post("/api/v1/buys", json=payload)


def _sale(client, **over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "buy_price": 800,
        "sell_price": 1200,
        "sell_shares": 30,
        "executed_shares": 30,
        "status": "自動",
        "account_type": "特定",
    }
    payload.update(over)
    return client.post("/api/v1/sales", json=payload)


# ---------------------------------------------------------------- OpenAPI


def test_openapi_holdings_paths_and_schemas(client, db):
    doc = client.get("/openapi.json").json()
    paths = doc["paths"]
    assert "post" in paths["/api/v1/holdings"]
    # 130c: the holding delete endpoint is abolished.
    assert "delete" not in paths.get("/api/v1/holdings/{id}", {})
    assert "get" in paths["/api/v1/holdings/{id}/events"]
    schemas = doc["components"]["schemas"]
    hin = schemas["HoldingIn"]
    for f in ("code", "broker", "account_type", "avg_price",
              "shares"):
        assert f in hin["properties"], f
    for f in ("code", "broker", "account_type", "avg_price",
              "shares"):
        assert f in hin["required"], f
    hout = schemas["HoldingOut"]["properties"]
    for f in ("id", "code", "name", "account_type",
              "avg_price", "shares"):
        assert f in hout, f
    ev = schemas["HoldingEventOut"]["properties"]
    for f in ("id", "code", "account_type", "kind", "source_type",
              "source_id", "delta_shares", "shares_before",
              "shares_after", "avg_price_before", "avg_price_after",
              "reverses_event_id", "created_at"):
        assert f in ev, f


# ---------------------------------------------------------------- create


def test_add_holding_creates_row_event_and_response(client, db):
    _seed_stock_only(db)
    r = _add(client, db)
    assert r.status_code == 201
    body = r.json()
    assert body["code"] == "9999"
    assert body["name"] == "テスト銘柄"
    assert body["account_type"] == "特定"
    assert float(body["avg_price"]) == 800.0
    assert body["shares"] == 100

    holding = _holding(db)
    assert holding is not None
    assert holding["id"] == body["id"]
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 800.0

    # 130c: the registration is recorded as a baseline event
    # carrying the registered absolute values, dated today.
    events = _events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "baseline"
    assert ev["source_type"] == "manual"
    assert ev["code"] == "9999"
    assert ev["account_type"] == "特定"
    assert ev["event_date"] == datetime.datetime.now(JST).date()
    assert ev["abs_shares"] == 100
    assert float(ev["abs_avg_price"]) == 800.0
    assert ev["delta_shares"] is None
    assert ev["reverses_event_id"] is None


def test_add_holding_same_code_other_account_is_allowed(client, db):
    seed_stock_holding(db)  # 9999 特定 already held
    # 同一証券会社で口座だけが違う分離の検証にする。
    _set_seeded_holding_broker(db)
    r = _add(client, db, account_type="NISA", avg_price=900, shares=20)
    assert r.status_code == 201
    rows = db.execute(
        "SELECT account_type, broker FROM holdings WHERE code = '9999'"
        " ORDER BY account_type"
    ).fetchall()
    assert len(rows) == 2
    assert all(row["broker"] == BROKER for row in rows)
    assert _holding(db, account_type="特定", broker=BROKER)["shares"] == 100
    assert _holding(db, account_type="NISA", broker=BROKER)["shares"] == 20


def test_add_holding_existing_key_replaces_with_baseline(client, db):
    # 130c: registering over an existing key is no longer a 409;
    # the new baseline replaces the holding with the registered
    # absolute values (no summing).
    seed_stock_holding(db)  # 9999 特定 already held: 100 @ 800
    # 同じキー（証券会社まで同じ）の既存保有として置く。
    _set_seeded_holding_broker(db)
    r = _add(client, db, avg_price=900, shares=20)
    assert r.status_code == 201
    rows = db.execute("SELECT * FROM holdings").fetchall()
    assert len(rows) == 1
    assert rows[0]["shares"] == 20
    assert float(rows[0]["avg_price"]) == 900.0
    events = _events(db)
    assert len(events) == 1
    assert events[0]["kind"] == "baseline"
    assert events[0]["abs_shares"] == 20
    assert float(events[0]["abs_avg_price"]) == 900.0


def test_add_holding_unknown_code_fetches_stock(client, db, monkeypatch):
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = _add(client, db, code="7777")
    assert r.status_code == 201
    assert r.json()["name"] == "テスト候補(株)"
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code = '7777'"
    ).fetchone()
    assert stock is not None
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    assert _holding(db, code="7777") is not None
    events = _events(db)
    assert len(events) == 1
    assert events[0]["kind"] == "baseline"


def test_add_holding_unknown_code_fetch_failure_is_502(client, db, monkeypatch):
    monkeypatch.setattr(
        main.httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = _add(client, db, code="0000")
    assert r.status_code == 502
    # Nothing is registered when the master info cannot be fetched.
    assert db.execute("SELECT count(*) c FROM stocks").fetchone()["c"] == 0
    assert db.execute("SELECT count(*) c FROM holdings").fetchone()["c"] == 0
    assert _events(db) == []


@pytest.mark.parametrize("payload", [
    {},  # everything missing
    {"code": "9999", "broker": BROKER, "account_type": "特定",
     "avg_price": 800},  # no shares
    {"code": "9999", "broker": BROKER, "account_type": "特定",
     "shares": 100},  # no avg_price
    {"code": "9999", "broker": BROKER, "avg_price": 800,
     "shares": 100},  # no account_type
    {"broker": BROKER, "account_type": "特定", "avg_price": 800,
     "shares": 100},  # no code
    {"code": "", "broker": BROKER, "account_type": "特定",
     "avg_price": 800, "shares": 100},
    {"code": "9999", "broker": BROKER, "account_type": "特定",
     "avg_price": 800, "shares": -1},
    {"code": "9999", "broker": BROKER, "account_type": "特定",
     "avg_price": -1, "shares": 100},
])
def test_add_holding_validation_is_422(client, db, payload):
    _seed_broker(db)
    r = client.post("/api/v1/holdings", json=payload)
    assert r.status_code == 422
    assert db.execute("SELECT count(*) c FROM holdings").fetchone()["c"] == 0
    assert _events(db) == []


# ------------------------------------------------- delete (130c: abolished)


def test_delete_endpoint_removed_is_404(client, db):
    # 130c: DELETE /api/v1/holdings/{id} no longer exists, for
    # snapshot rows, manually added rows and trade-linked rows
    # alike; holdings are zeroed via align (実績に合わせる 0株).
    seed_stock_holding(db)
    holding = _holding(db)
    r = client.delete(f"/api/v1/holdings/{holding['id']}")
    assert r.status_code == 404
    assert _holding(db) is not None
    assert _events(db) == []


def test_delete_manually_added_holding_is_404(client, db):
    _seed_stock_only(db)
    created = _add(client, db).json()
    r = client.delete(f"/api/v1/holdings/{created['id']}")
    assert r.status_code == 404
    assert _holding(db) is not None


def test_delete_unknown_id_is_404(client, db):
    r = client.delete("/api/v1/holdings/999999")
    assert r.status_code == 404


# ---------------------------------------------------------------- events


def test_holding_events_newest_first_with_fields(client, db):
    seed_stock_holding(db)  # 100 @ 800
    buy = _buy(client).json()  # +50 @ 1000 -> 150 @ 866.67
    sale = _sale(client).json()  # -30 -> 120 @ 866.67
    holding = _holding(db)

    r = client.get(f"/api/v1/holdings/{holding['id']}/events")
    assert r.status_code == 200
    events = r.json()
    # 129a: the starting baseline for the seeded legacy holding is
    # listed too (oldest, so last in newest-first order).
    assert len(events) == 3
    sell_ev, buy_ev = events[0], events[1]  # newest first

    assert sell_ev["kind"] == "sell"
    assert sell_ev["source_type"] == "sale"
    assert sell_ev["source_id"] == sale["id"]
    assert sell_ev["delta_shares"] == -30
    assert sell_ev["shares_before"] == 150
    assert sell_ev["shares_after"] == 120
    assert float(sell_ev["avg_price_before"]) == pytest.approx(866.67, abs=0.01)
    assert float(sell_ev["avg_price_after"]) == pytest.approx(866.67, abs=0.01)
    assert sell_ev["reverses_event_id"] is None
    assert sell_ev["created_at"]

    assert buy_ev["kind"] == "buy"
    assert buy_ev["source_type"] == "buy_lot"
    assert buy_ev["source_id"] == buy["id"]
    assert buy_ev["delta_shares"] == 50
    assert buy_ev["shares_before"] == 100
    assert buy_ev["shares_after"] == 150
    assert float(buy_ev["avg_price_before"]) == 800.0
    assert float(buy_ev["avg_price_after"]) == pytest.approx(866.67, abs=0.01)


def test_holding_events_after_cancel_new_model_has_no_reversal(
        client, db):
    # 要対応-1 修正: 新モデルの取消はイベントを積まない（記録のみ）。
    seed_stock_holding(db)
    buy = _buy(client, shares=100, executed_shares=50,
               status="一部約定").json()
    assert client.post(f"/api/v1/buys/{buy['id']}/cancel").status_code == 200
    holding = _holding(db)

    events = client.get(f"/api/v1/holdings/{holding['id']}/events").json()
    # 129a: baseline + buy only; the buy is neither reversed nor voided.
    assert len(events) == 2
    buy_ev = events[0]
    assert buy_ev["kind"] == "buy"
    assert buy_ev["source_type"] == "buy_lot"
    assert buy_ev["source_id"] == buy["id"]
    assert buy_ev["delta_shares"] == 50


def test_holding_events_for_manual_add(client, db):
    _seed_stock_only(db)
    created = _add(client, db).json()
    r = client.get(f"/api/v1/holdings/{created['id']}/events")
    assert r.status_code == 200
    events = r.json()
    assert len(events) == 1
    # 130c: a manual registration is a baseline event.
    assert events[0]["kind"] == "baseline"
    assert events[0]["source_type"] == "manual"
    assert events[0]["code"] == "9999"
    assert events[0]["account_type"] == "特定"


def test_holding_events_unknown_id_is_404(client, db):
    r = client.get("/api/v1/holdings/999999/events")
    assert r.status_code == 404


def test_holding_events_scoped_per_account(client, db):
    seed_stock_holding(db)  # 特定
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', 'NISA', 900, 20)"
    )
    db.commit()
    assert _buy(client).status_code == 201  # links 特定 only

    nisa = _holding(db, account_type="NISA")
    r = client.get(f"/api/v1/holdings/{nisa['id']}/events")
    assert r.status_code == 200
    assert r.json() == []

    tokutei = _holding(db, account_type="特定")
    events = client.get(f"/api/v1/holdings/{tokutei['id']}/events").json()
    # 129a: baseline + buy for the seeded legacy holding.
    assert len(events) == 2
    assert events[0]["kind"] == "buy"


# ---------------------------------------------------------------- page


def test_dashboard_holdings_controls(client, db):
    seed_stock_holding(db)
    r = client.get("/")
    assert r.status_code == 200
    page = r.text
    # Add button and its modal fields.
    assert "追加" in page
    for field in ("code", "broker", "account_type", "avg_price",
                  "shares"):
        assert f'name="{field}"' in page, field
    # Lent shares, ordered shares and custody type are not inputs
    # of the add form: the three were dropped from the app entirely
    # (columns, API and CSV import mapping alike).
    for field in ("lent_shares", "ordered_shares", "custody_type"):
        assert f'name="{field}"' not in page, field
    # Per-row action: the detail link to the stock detail page.
    # (130c: the per-row delete button is abolished; the align
    # button that replaces it is pinned in
    # test_holding_align_130c.py. Issue #75: the per-row history
    # button and its modal were replaced by a link that opens the
    # stock detail page in a new tab.)
    assert "data-holding-delete" not in page
    assert "/api/v1/holdings" in page
    assert "data-holding-history" not in page
    assert 'href="/stocks/9999"' in page
    assert 'target="_blank"' in page


# ------------------------------------------------- mixed manual / linkage
# Trade cancels under the new model are mark-only (要対応-1 修正),
# so a manual add on top of a sale no longer blocks the sale's
# cancel — and, because nothing is rolled back, the re-added row
# is never overwritten by the sale's before-state either.
# (130c: the holding's own delete is abolished, so the former
# delete-based cases here are gone; a manual re-add is a baseline.)


def test_readded_holding_after_full_sale(client, db):
    seed_stock_holding(db)  # 100 @ 800
    # 既存保有・売却・再追加を同じ証券会社キーに揃える。
    _set_seeded_holding_broker(db)
    _sale(client, broker=BROKER, sell_shares=100, executed_shares=100)
    assert _holding(db, broker=BROKER) is None
    _add(client, db, avg_price=900, shares=50)
    holding = _holding(db, broker=BROKER)
    assert holding["shares"] == 50
    assert float(holding["avg_price"]) == 900.0
    # 130c: the re-add is a baseline, not an "add" event.
    events = _events(db)
    assert [e["kind"] for e in events] == [
        "baseline", "sell", "baseline"]
    assert all(e["broker"] == BROKER for e in events)


def test_cancel_sale_marks_only_with_manual_readd(client, db):
    seed_stock_holding(db)
    # 既存保有・売却・再追加を同じ証券会社キーに揃える。同一キーで
    # 取消が再追加行を上書きしないことの検証にする。
    _set_seeded_holding_broker(db)
    sale = _sale(client, broker=BROKER, sell_shares=200,
                 executed_shares=100).json()
    assert _holding(db, broker=BROKER) is None
    _add(client, db, avg_price=900, shares=50)
    r = client.post(f"/api/v1/sales/{sale['id']}/cancel")
    assert r.status_code == 200
    # Mark-only: the manually re-added holding is untouched (no
    # rollback overwrites it), and the sale is marked cancelled.
    holding = _holding(db, broker=BROKER)
    assert holding["shares"] == 50
    assert float(holding["avg_price"]) == 900.0
    sales = client.get("/api/v1/sales").json()
    assert sales[0]["cancelled_at"] is not None
    events = _events(db)
    assert [e["kind"] for e in events] == [
        "baseline", "sell", "baseline"]
    assert all(e["broker"] == BROKER for e in events)


def test_buy_on_manual_add_and_cancel_marks_only(client, db):
    _seed_stock_only(db)
    _add(client, db)  # manual baseline: 100 @ 800
    buy = _buy(client, broker=BROKER, avg_price=1000, shares=100,
               executed_shares=50,
               status="一部約定",
               baseline_included=False).json()  # -> 150 shares
    holding = _holding(db)
    assert holding["shares"] == 150
    # Cancelling the buy is mark-only under the new model, so the
    # buy event still stands and the holding does not move.
    assert client.post(f"/api/v1/buys/{buy['id']}/cancel").status_code == 200
    holding = _holding(db)
    assert holding["shares"] == 150
