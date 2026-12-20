"""Holdings linkage （売買履歴と保有の連動） and cancellation.

Domain rules under test:
- buy_lots and sales carry an account_type （特定 / NISA). A trade
  without one (including every pre-existing row, whose account_type
  stays NULL) never touches holdings.
- A buy links only when its final status is 約定済: it creates the
  holdings row for (code, account_type) or adds to it with a
  weighted-average price, recording a holding_events row. When the
  code is not in the stock master yet, the master row is
  resolved from the accumulated master data (existing stocks ->
  J-Quants master -> quotation master, same as
  purchase-candidate registration); if the resolution fails the
  buy itself is rejected with 502.
- A sale links by executed_shares: it subtracts from the holding
  and deletes the row at zero shares. Exceeding the holding (or
  having no holding at all) is a 422 and registers nothing.
- Cancelling a trade (POST .../cancel) marks it cancelled_at.
  Since 130a the cancel is mark-only for every trade, new model
  or legacy: the executed part keeps standing in the derivation
  (spec 3.7), no reversal event is posted, and a later event
  never blocks the cancel (a second cancel still 409s).
- Deleting a linked trade voids its delta events (voided_at) and
  rebuilds the holding from the remaining events (spec 3.2),
  with no ordering constraint; deleting a cancelled trade voids
  there, because its cancel only marked it. Legacy-only trades
  are brought onto the same model on delete (130a): the key's
  legacy events are converted in place (or, behind a new-model
  starting baseline, the baseline is corrected by the trade's
  share) and the trade's event voided, so the holding re-derives
  the same way.

Conventions pinned here for the event log: delta_shares is signed
(buy +, sale -), shares_before is 0 and avg_price_before is NULL
when the holding did not exist, and avg_price_after is NULL when
the holding no longer exists after the event.
"""
import pytest
from conftest import seed_stock_holding
from test_fetch import FakeResponse, make_fake_client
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
    exists = db.execute(
        "SELECT to_regclass('holding_events') AS t"
    ).fetchone()["t"]
    if not exists:
        return []
    return db.execute(
        "SELECT * FROM holding_events ORDER BY id"
    ).fetchall()


def _holding(db, code="9999", account_type="特定"):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s",
        (code, account_type),
    ).fetchone()


def _seed_stock_only(db, code="9999"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, 'テスト銘柄', '東証')",
        (code,),
    )
    db.commit()


def _buy(client, **over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "avg_price": 1000,
        "shares": 100,
        "executed_date": "2026-11-20",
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
        "sell_shares": 100,
        "executed_shares": 30,
        "status": "自動",
        "account_type": "特定",
    }
    payload.update(over)
    return client.post("/api/v1/sales", json=payload)


# ---------------------------------------------------------------- OpenAPI


def test_openapi_cancel_paths_and_trade_fields(client, db):
    doc = client.get("/openapi.json").json()
    paths = doc["paths"]
    for p in ("/api/v1/buys/{lot_id}/cancel", "/api/v1/sales/{sale_id}/cancel"):
        assert p in paths, p
        assert "post" in paths[p], p
    schemas = doc["components"]["schemas"]
    for name in ("BuyIn", "SaleIn"):
        assert "account_type" in schemas[name]["properties"], name
    for name in ("BuyOut", "SaleOut"):
        props = schemas[name]["properties"]
        assert "account_type" in props, name
        assert "cancelled_at" in props, name


# ---------------------------------------------------------------- buy linkage


def test_buy_executed_creates_holding_and_event(client, db):
    _seed_stock_only(db)
    r = _buy(client)
    assert r.status_code == 201
    body = r.json()
    assert body["account_type"] == "特定"
    assert body["cancelled_at"] is None

    holding = _holding(db)
    assert holding is not None
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 1000.0

    events = _events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["code"] == "9999"
    assert ev["account_type"] == "特定"
    assert ev["kind"] == "buy"
    assert ev["source_type"] == "buy_lot"
    assert ev["source_id"] == body["id"]
    assert ev["delta_shares"] == 100
    assert ev["shares_before"] == 0
    assert ev["shares_after"] == 100
    assert ev["avg_price_before"] is None
    assert float(ev["avg_price_after"]) == 1000.0
    assert ev["reverses_event_id"] is None
    assert ev["created_at"] is not None


def test_buy_executed_adds_with_weighted_average(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    r = _buy(client)
    assert r.status_code == 201

    holding = _holding(db)
    assert holding["shares"] == 200
    # (800*100 + 1000*100) / 200
    assert float(holding["avg_price"]) == 900.0

    events = _events(db)
    # 129a: a starting baseline for the legacy holding precedes
    # the buy delta event.
    assert len(events) == 2
    assert events[0]["kind"] == "baseline"
    ev = events[1]
    assert ev["delta_shares"] == 100
    assert ev["shares_before"] == 100
    assert ev["shares_after"] == 200
    assert float(ev["avg_price_before"]) == 800.0
    assert float(ev["avg_price_after"]) == 900.0


def test_buy_default_status_links(client, db):
    # No status in the payload: the stored status defaults to 約定済,
    # so the buy links.
    _seed_stock_only(db)
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "9999",
            "name": "テスト銘柄",
            "avg_price": 500,
            "shares": 10,
            "account_type": "NISA",
        },
    )
    assert r.status_code == 201
    assert r.json()["status"] == "約定済"
    holding = _holding(db, account_type="NISA")
    assert holding is not None
    assert holding["shares"] == 10
    assert float(holding["avg_price"]) == 500.0
    assert len(_events(db)) == 1


@pytest.mark.parametrize("status", ["注文中", "一部約定"])
def test_buy_unexecuted_does_not_link(client, db, status):
    _seed_stock_only(db)
    r = _buy(client, status=status)
    assert r.status_code == 201
    assert r.json()["account_type"] == "特定"
    assert _holding(db) is None
    assert _events(db) == []


def test_buy_without_account_type_does_not_link(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "9999",
            "name": "テスト銘柄",
            "avg_price": 1000,
            "shares": 100,
            "status": "約定済",
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["account_type"] is None
    assert body["cancelled_at"] is None
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 800.0
    assert _events(db) == []


def test_buy_links_only_its_account(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    r = _buy(client, account_type="NISA", avg_price=1200, shares=50)
    assert r.status_code == 201
    nisa = _holding(db, account_type="NISA")
    assert nisa is not None
    assert nisa["shares"] == 50
    assert float(nisa["avg_price"]) == 1200.0
    tokutei = _holding(db, account_type="特定")
    assert tokutei["shares"] == 100
    assert float(tokutei["avg_price"]) == 800.0


def test_buy_unknown_code_fetches_stock_info(client, db, monkeypatch):
    # The code is not in the stock master: registering the buy (with
    # linkage) resolves the master row from the accumulated master
    # data, like candidate registration. (Verified without a name
    # in the payload; when a name is supplied the
    # resolution-vs-supplied-name precedence is not pinned by the
    # spec.)
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "7777",
            "avg_price": 900,
            "shares": 10,
            "status": "約定済",
            "account_type": "特定",
        },
    )
    assert r.status_code == 201
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code = '7777'"
    ).fetchone()
    assert stock is not None
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    holding = _holding(db, code="7777")
    assert holding is not None
    assert holding["shares"] == 10
    assert float(holding["avg_price"]) == 900.0
    assert len(_events(db)) == 1


def test_buy_unknown_code_fetch_failure_is_502(client, db, monkeypatch):
    monkeypatch.setattr(
        main.httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "0000",
            "avg_price": 900,
            "shares": 10,
            "status": "約定済",
            "account_type": "特定",
        },
    )
    assert r.status_code == 502
    # Nothing is registered when the master info cannot be fetched.
    assert db.execute("SELECT count(*) c FROM buy_lots").fetchone()["c"] == 0
    assert db.execute("SELECT count(*) c FROM stocks").fetchone()["c"] == 0
    assert db.execute("SELECT count(*) c FROM holdings").fetchone()["c"] == 0
    assert _events(db) == []


# ---------------------------------------------------------------- sale linkage


def test_sale_executed_shares_reduce_holding(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    r = _sale(client)
    assert r.status_code == 201
    body = r.json()
    assert body["account_type"] == "特定"
    assert body["cancelled_at"] is None

    holding = _holding(db)
    assert holding["shares"] == 70
    assert float(holding["avg_price"]) == 800.0  # a sale never moves the average

    events = _events(db)
    # 129a: a starting baseline for the legacy holding precedes
    # the sell delta event.
    assert len(events) == 2
    assert events[0]["kind"] == "baseline"
    ev = events[1]
    assert ev["code"] == "9999"
    assert ev["account_type"] == "特定"
    assert ev["kind"] == "sell"
    assert ev["source_type"] == "sale"
    assert ev["source_id"] == body["id"]
    assert ev["delta_shares"] == -30
    assert ev["shares_before"] == 100
    assert ev["shares_after"] == 70
    assert float(ev["avg_price_before"]) == 800.0
    assert float(ev["avg_price_after"]) == 800.0
    assert ev["reverses_event_id"] is None


def test_sale_all_shares_deletes_holding(client, db):
    seed_stock_holding(db)
    r = _sale(client, executed_shares=100)
    assert r.status_code == 201
    assert _holding(db) is None
    events = _events(db)
    # 129a: baseline + sell.
    assert len(events) == 2
    assert events[1]["shares_after"] == 0
    assert events[1]["avg_price_after"] is None


def test_sale_exceeding_holding_is_422(client, db):
    seed_stock_holding(db)  # 100 shares
    r = _sale(client, executed_shares=101, sell_shares=101)
    assert r.status_code == 422
    assert db.execute("SELECT count(*) c FROM sales").fetchone()["c"] == 0
    assert _holding(db)["shares"] == 100
    assert _events(db) == []


def test_sale_without_holding_is_422(client, db):
    _seed_stock_only(db)
    r = _sale(client, executed_shares=10)
    assert r.status_code == 422
    assert db.execute("SELECT count(*) c FROM sales").fetchone()["c"] == 0
    assert _events(db) == []


def test_sale_wrong_account_is_422(client, db):
    seed_stock_holding(db)  # 特定 only
    r = _sale(client, account_type="NISA", executed_shares=10)
    assert r.status_code == 422
    assert db.execute("SELECT count(*) c FROM sales").fetchone()["c"] == 0
    assert _holding(db)["shares"] == 100


def test_sale_zero_executed_does_not_link(client, db):
    seed_stock_holding(db)
    r = _sale(client, executed_shares=0)
    assert r.status_code == 201
    assert r.json()["account_type"] == "特定"
    assert _holding(db)["shares"] == 100
    assert _events(db) == []


def test_sale_without_account_type_does_not_link(client, db):
    seed_stock_holding(db)
    r = client.post(
        "/api/v1/sales",
        json={
            "code": "9999",
            "name": "テスト銘柄",
            "buy_price": 800,
            "sell_price": 1200,
            "sell_shares": 100,
            "executed_shares": 30,
            "status": "自動",
        },
    )
    assert r.status_code == 201
    assert r.json()["account_type"] is None
    assert _holding(db)["shares"] == 100
    assert _events(db) == []


# ---------------------------------------------------------------- cancel: buys


def test_cancel_buy_marks_only_new_model(client, db):
    # 要対応-1 修正: 129a の新モデル取引の取消は cancelled_at の
    # 記録のみで、ロールバック（reversal）も void もしない。
    _seed_stock_only(db)
    # 129c: 完全約定した注文は取り消せないため、約定済みの分を
    # そのままに注文株数を増やして一部約定の注文にする。
    buy_id = _buy(client, shares=200, executed_shares=100,
                  status="一部約定").json()["id"]

    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200
    assert r.json()["cancelled_at"] is not None

    # The holding row created by the buy stays: the executed part
    # keeps standing in the derivation.
    holding = _holding(db)
    assert holding is not None
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 1000.0

    events = _events(db)
    assert len(events) == 1
    assert events[0]["voided_at"] is None

    listed = client.get("/api/v1/buys").json()
    assert listed[0]["cancelled_at"] is not None


def test_cancel_buy_marks_only_existing_holding(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    buy_id = _buy(client, shares=200, executed_shares=100,
                  status="一部約定").json()["id"]
    assert float(_holding(db)["avg_price"]) == 900.0

    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200
    holding = _holding(db)
    assert holding["shares"] == 200
    assert float(holding["avg_price"]) == 900.0


def test_cancel_twice_is_409(client, db):
    _seed_stock_only(db)
    buy_id = _buy(client, shares=200, executed_shares=100,
                  status="一部約定").json()["id"]
    assert client.post(f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    assert client.post(f"/api/v1/buys/{buy_id}/cancel").status_code == 409


def test_cancel_unknown_id_is_404(client, db):
    assert client.post("/api/v1/buys/424242/cancel").status_code == 404
    assert client.post("/api/v1/sales/424242/cancel").status_code == 404


def test_cancel_new_model_not_blocked_by_later_event(client, db):
    _seed_stock_only(db)
    buy1 = _buy(client, avg_price=1000, shares=200,
                executed_shares=100, status="一部約定").json()["id"]
    buy2 = _buy(client, avg_price=1200, shares=200,
                executed_shares=100, status="一部約定").json()["id"]
    holding = _holding(db)
    assert holding["shares"] == 200
    assert float(holding["avg_price"]) == 1100.0

    # New-model cancels are mark-only, so a later event does not
    # block them and the holding never moves.
    assert client.post(f"/api/v1/buys/{buy1}/cancel").status_code == 200
    buys = {b["id"]: b for b in client.get("/api/v1/buys").json()}
    assert buys[buy1]["cancelled_at"] is not None
    assert client.post(f"/api/v1/buys/{buy2}/cancel").status_code == 200
    holding = _holding(db)
    assert holding["shares"] == 200
    assert float(holding["avg_price"]) == 1100.0


def test_cancel_new_model_not_blocked_by_later_event_of_other_kind(
        client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    # Explicit executed dates state the chronology (sale first,
    # then the buy), as derivation is date-ordered.
    sale_id = _sale(client, executed_shares=30,
                    executed_date="2026-11-24").json()["id"]
    buy_id = _buy(client, avg_price=900, shares=20,
                  executed_shares=10, status="一部約定",
                  executed_date="2026-11-25").json()["id"]
    # 100 - 30 + 10 = 80 shares; both cancels are mark-only.
    assert client.post(f"/api/v1/sales/{sale_id}/cancel").status_code == 200
    assert client.post(f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    holding = _holding(db)
    assert holding["shares"] == 80
    assert float(holding["avg_price"]) == 812.5


def test_cancel_unlinked_buy_marks_only(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    plain = client.post(
        "/api/v1/buys",
        json={"code": "9999", "name": "テスト銘柄", "status": "注文中"},
    ).json()
    pending = _buy(client, status="注文中").json()
    for buy_id in (plain["id"], pending["id"]):
        r = client.post(f"/api/v1/buys/{buy_id}/cancel")
        assert r.status_code == 200
        assert r.json()["cancelled_at"] is not None
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 800.0
    assert _events(db) == []


# ---------------------------------------------------------------- cancel: sales


def test_cancel_sale_marks_only_new_model(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    sale_id = _sale(client, executed_shares=30).json()["id"]
    assert _holding(db)["shares"] == 70

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200
    assert r.json()["cancelled_at"] is not None

    # Mark-only: the executed sale keeps standing, no reversal.
    holding = _holding(db)
    assert holding["shares"] == 70
    assert float(holding["avg_price"]) == 800.0

    events = _events(db)
    assert [ev["kind"] for ev in events] == ["baseline", "sell"]
    assert all(ev["voided_at"] is None for ev in events)


def test_cancel_sale_marks_only_deleted_holding(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    # 129c: 完全約定した注文は取り消せないため、注文株数を増やして
    # 一部約定のまま全株を売却した形にする。
    sale_id = _sale(client, sell_shares=200,
                    executed_shares=100).json()["id"]
    assert _holding(db) is None

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200
    # Mark-only: the row deleted by the executed sale stays deleted.
    assert _holding(db) is None
    assert [ev["kind"] for ev in _events(db)] == ["baseline", "sell"]


def test_cancel_sale_twice_is_409(client, db):
    seed_stock_holding(db)
    sale_id = _sale(client, executed_shares=30).json()["id"]
    assert client.post(f"/api/v1/sales/{sale_id}/cancel").status_code == 200
    assert client.post(f"/api/v1/sales/{sale_id}/cancel").status_code == 409


# ---------------------------------------------------------------- delete


def test_delete_linked_buy_voids_event(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    buy_id = _buy(client).json()["id"]
    # 129a: events are [baseline, buy]; the buy is the linkage event.
    original = _events(db)[1]
    assert float(_holding(db)["avg_price"]) == 900.0

    assert client.delete(f"/api/v1/buys/{buy_id}").status_code == 204
    assert db.execute("SELECT count(*) c FROM buy_lots").fetchone()["c"] == 0
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 800.0

    # 要対応-1 修正: 削除は void で表し、reversal は作らない。
    events = _events(db)
    assert len(events) == 2
    assert events[1]["id"] == original["id"]
    assert events[1]["voided_at"] is not None


def test_delete_buy_not_blocked_by_later_event(client, db):
    _seed_stock_only(db)
    buy1 = _buy(client, avg_price=1000, shares=100).json()["id"]
    _buy(client, avg_price=1200, shares=100)
    # New-model deletes have no ordering constraint: voiding buy1
    # leaves buy2 standing on its own.
    assert client.delete(f"/api/v1/buys/{buy1}").status_code == 204
    assert db.execute("SELECT count(*) c FROM buy_lots").fetchone()["c"] == 1
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 1200.0


def test_delete_sale_not_blocked_by_later_event(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    # 129a: derivation is date-ordered, so the intended chronology
    # (sale first, then the buy) is stated with explicit executed
    # dates instead of relying on registration order.
    sale_id = _sale(client, executed_shares=30,
                    executed_date="2026-11-24").json()["id"]
    buy_id = _buy(client, avg_price=900, shares=10,
                  executed_date="2026-11-25").json()["id"]
    holding = _holding(db)
    assert holding["shares"] == 80
    assert float(holding["avg_price"]) == 812.5

    # No ordering constraint: the sale deletes first, and the
    # holding rebuilds from baseline + buy.
    assert client.delete(f"/api/v1/sales/{sale_id}").status_code == 204
    assert db.execute("SELECT count(*) c FROM sales").fetchone()["c"] == 0
    holding = _holding(db)
    assert holding["shares"] == 110
    assert float(holding["avg_price"]) == pytest.approx(89000 / 110)
    # baseline + sell (voided) + buy
    assert len(_events(db)) == 3

    assert client.delete(f"/api/v1/buys/{buy_id}").status_code == 204
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 800.0


def test_delete_cancelled_buy_voids_event(client, db):
    _seed_stock_only(db)
    buy_id = _buy(client, shares=200, executed_shares=100,
                  status="一部約定").json()["id"]
    # The new-model cancel only marks, so the holding still stands.
    assert client.post(f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    assert _holding(db)["shares"] == 100
    # Deleting the cancelled buy voids its event here.
    assert client.delete(f"/api/v1/buys/{buy_id}").status_code == 204
    assert _holding(db) is None
    events = _events(db)
    assert len(events) == 1
    assert events[0]["voided_at"] is not None


def test_delete_linked_sale_voids_event(client, db):
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    sale_id = _sale(client, executed_shares=40).json()["id"]
    assert _holding(db)["shares"] == 60

    assert client.delete(f"/api/v1/sales/{sale_id}").status_code == 204
    assert db.execute("SELECT count(*) c FROM sales").fetchone()["c"] == 0
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 800.0
    events = _events(db)
    # 129a: baseline + sell (voided); no delete reversal.
    assert len(events) == 2
    assert events[1]["kind"] == "sell"
    assert events[1]["voided_at"] is not None


def test_delete_unlinked_buy_still_works(client, db):
    r = client.post(
        "/api/v1/buys", json={"code": "9999", "name": "テスト銘柄"}
    )
    buy_id = r.json()["id"]
    assert client.delete(f"/api/v1/buys/{buy_id}").status_code == 204
    assert db.execute("SELECT count(*) c FROM buy_lots").fetchone()["c"] == 0
    assert _events(db) == []


# ---------------------------------------------------------------- history page


def test_history_page_linkage_ui(client, db):
    seed_stock_holding(db)
    linked = _buy(client, shares=200, executed_shares=100,
                  status="一部約定").json()
    client.post(
        "/api/v1/buys",
        json={"code": "9999", "name": "テスト銘柄", "status": "約定済"},
    )

    page = client.get("/orders-and-stock-events").text
    # The history screen asks for the account type again (required
    # select in the add dialogs, column in the tables), so a screen
    # registration names the account it links to.
    assert 'name="account_type"' in page
    # The wording is the unified 口座; 口座区分 appears nowhere.
    assert "口座区分" not in page
    # The link-state column is gone (owner decision: every row
    # read 対象外 in production, so the tags carried no
    # information; the dedicated spec lives in
    # tests/test_history_link_state.py). Both rows still render,
    # and each offers a cancel action.
    assert "反映済み" not in page
    assert "対象外" not in page
    assert page.count('data-cancel="buys"') == 2

    assert client.post(f"/api/v1/buys/{linked['id']}/cancel").status_code == 200
    page = client.get("/orders-and-stock-events").text
    # 129c: the cancelled row's status carries a 取消済み tag
    # (spec 3.7). The cancel button is no longer removed: since
    # the dialog fix (2nd round) every row always renders all
    # four actions and unusable ones are disabled (delete stays).
    assert "取消済み" in page
    assert page.count('data-cancel="buys"') == 2
    assert page.count('data-del="buys"') == 2


# ------------------------------------- named buys still fetch the master


def _nagoya_fake_client():
    base = make_fake_client()

    class NagoyaClient(base):
        async def get(self, url):
            if "/7777.T" in url:
                return FakeResponse(404, "not found")
            r = await super().get(url)
            if "/7777." in url and r.status_code == 200:
                return type(r)(200, UNKNOWN_CODE_PAGE)
            return r

    return NagoyaClient


def test_buy_named_unknown_code_fetches_stock_info(client, db, monkeypatch):
    # A name in the payload must not bypass the stock resolution
    # when the buy links: the stock master needs the resolved name
    # and market (a market-less master row would fail every
    # nightly fetch).
    # buy_lots itself keeps the name as supplied.
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "7777",
            "name": "入力した名前",
            "avg_price": 900,
            "shares": 10,
            "status": "約定済",
            "account_type": "特定",
        },
    )
    assert r.status_code == 201
    assert r.json()["name"] == "入力した名前"
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code = '7777'"
    ).fetchone()
    assert stock is not None
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    holding = _holding(db, code="7777")
    assert holding is not None
    assert holding["shares"] == 10
    assert float(holding["avg_price"]) == 900.0
    assert len(_events(db)) == 1


def test_buy_named_unknown_code_nagoya_market(client, db, monkeypatch):
    # The market comes from the fetched page, so a code listed only
    # in Nagoya registers as 名証 (not NULL, not 東証).
    monkeypatch.setattr(main.httpx, "AsyncClient", _nagoya_fake_client())
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "7777",
            "name": "入力した名前",
            "avg_price": 900,
            "shares": 10,
            "status": "約定済",
            "account_type": "特定",
        },
    )
    assert r.status_code == 201
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code = '7777'"
    ).fetchone()
    assert stock is not None
    assert stock["market"] == "名証"


def test_buy_named_unknown_code_fetch_failure_is_502(client, db, monkeypatch):
    # With a name supplied the fetch failure is still a 502 and
    # nothing is registered (no buy, no master row, no holding,
    # no event).
    monkeypatch.setattr(
        main.httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "0000",
            "name": "入力した名前",
            "avg_price": 900,
            "shares": 10,
            "status": "約定済",
            "account_type": "特定",
        },
    )
    assert r.status_code == 502
    assert db.execute("SELECT count(*) c FROM buy_lots").fetchone()["c"] == 0
    assert db.execute("SELECT count(*) c FROM stocks").fetchone()["c"] == 0
    assert db.execute("SELECT count(*) c FROM holdings").fetchone()["c"] == 0
    assert _events(db) == []


def test_buy_named_unknown_code_without_linkage_skips_fetch(
    client, db, monkeypatch
):
    # Without linkage (no account type), registration keeps the
    # existing behavior: no stock resolution happens, so even a
    # code that could not be resolved registers as before.
    monkeypatch.setattr(
        main.httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "0000",
            "name": "入力した名前",
            "avg_price": 900,
            "shares": 10,
            "status": "約定済",
        },
    )
    assert r.status_code == 201
    assert _events(db) == []


# ---------------------- sale cancel and the deleted row


def test_cancel_sale_leaves_deleted_holding_row_deleted(client, db):
    # A sale of every share deletes the holdings row; cancelling
    # the (new-model) sale only marks it, so the row stays deleted.
    # The sell event still carries the before state for reference.
    seed_stock_holding(db)  # 特定: 100 shares @ 800
    sale_id = _sale(client, sell_shares=200,
                    executed_shares=100).json()["id"]
    assert _holding(db) is None
    # 129a: events are [baseline, sell]; the sell carries the
    # before state.
    ev = _events(db)[1]
    assert ev["shares_before"] == 100
    assert float(ev["avg_price_before"]) == 800.0

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200
    assert _holding(db) is None
