"""Prev-close fallback when the current price is not displayed (#175).

Before the market opens (and at other times when the Yahoo quote
page's price board shows "---"), parse_jp_page yields price=None even
for a real stock. The confirmed spec (policy B):

- fetch_one_quote(code, *, allow_no_price=False): the default keeps
  the current behaviour (price None -> RuntimeError). With
  allow_no_price=True a fetched page whose price is None returns
  (market, name, None, fields) instead of raising; a price <= 0 is
  still an error either way, and a code that cannot be fetched at
  all (every suffix 404) still raises.
- Candidate preview (GET /api/v1/candidates/preview/{code}):
  current price present -> 200, close_price=current price,
  price_is_prev_close=false. No current price but a positive
  previous close in the page fields -> 200, close_price=previous
  close, price_is_prev_close=true. Neither -> 200 with no price
  (close_price=None, price_is_prev_close=false; 2026-12-20
  decision: having no price is not a reason to block preview or
  registration). Unknown code -> 404 "銘柄が見つかりませんでした"
  as before.
  The page labels the preview price "（前日終値 X円）" on fallback
  and "（現在値 X円）" otherwise, and shows the error detail
  verbatim except for 404, which keeps the not-found wording.
- Candidate registration (POST /api/v1/candidates): the fallback
  registers without writing any price store (#441; no daily
  snapshot, as before). The response price is the listed price
  (current_prices close, or the latest snapshot's previous close
  as substitute, answering price_is_prev_close=true only for that
  substitute); list/update responses always answer false. A
  fetched price alone is not stored, so with no snapshot the
  response price is None like the list. Neither a fetched price
  nor a listed price -> registered with no price (close_price=None,
  price_is_prev_close=false; the list shows "―"). Unknown code
  -> 502 as before and nothing is
  registered. The success dialog says the candidate was registered
  with the previous close when the fallback applied.
- Name resolution routes (buy registration via _fetch_stock_info,
  POST /api/v1/holdings for an unknown code, holdings import rows
  with an unknown code) must succeed when the page is fetchable
  but carries no price, registering name and market; a fetch that
  fails outright keeps failing as before.

Later change (candidates priority / name-resolution correction):
the register form's name resolution now uses
GET /api/v1/stocks/resolve/{code} and shows no price, so the two
page-wording tests below were re-pointed at where the fallback
distinction and the error detail now live (the retained preview
API's response flag, the registration result dialog, and the
shared apiFailureMessage helper). The preview endpoint itself is
retained and its API tests above are unchanged.

Fixtures follow the existing fakes: JP_PAGE_NO_TRADE (board "---",
previous close 3029.0) models "no current price, previous close
available"; the same page with the previous-close row also "---"
models "neither available".
"""
import asyncio

import httpx
import pytest
from test_candidates import _named_fake_client
from test_fetch import FakeResponse, make_fake_client
from test_holdings_import import FULL_MAPPING, _csv, _import, _seed_broker
from test_parse import JP_PAGE, JP_PAGE_NO_TRADE

from app import main

NOT_FOUND_DETAIL = "銘柄が見つかりませんでした"

_TITLE = (
    "<html><head><title>"
    + "テスト候補(株)" + "【" + "7777" + "】"
    + "：株価・株式情報 - Yahoo!ファイナンス</title></head>"
)
# Board "---", previous close 3029.0, with a parseable stock name.
NO_PRICE_PAGE = JP_PAGE_NO_TRADE.replace("<html>", _TITLE, 1)
# Same page, but the previous-close row is "---" too: neither the
# current price nor the previous close is available.
NO_PRICE_NO_PREV_PAGE = NO_PRICE_PAGE.replace(
    '<span class="_StyledNumber__value_2">3,029</span>', "---"
)
# A page whose board shows 0: an abnormal (non-positive) price.
ZERO_PRICE_PAGE = JP_PAGE.replace(">1,000</span>", ">0</span>", 1)


def _fixed_page_client(page):
    """An httpx.AsyncClient stand-in serving `page` for every URL."""

    class FixedPageClient:
        def __init__(self, headers=None, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            return FakeResponse(200, page)

    return FixedPageClient


def _named_page_client(page):
    """make_fake_client variant serving `page` for code 7777 only,
    in the shape of test_candidates._named_fake_client."""
    base = make_fake_client()

    class NamedPageClient(base):
        async def get(self, url):
            r = await super().get(url)
            if "/7777." in url and r.status_code == 200:
                return type(r)(200, page)
            return r

    return NamedPageClient


# ------------------------------------------------------- fetch_one_quote


@pytest.mark.parametrize("kwargs", [{}, {"allow_no_price": False}])
def test_fetch_one_quote_default_raises_when_no_price(monkeypatch, kwargs):
    # The default (and an explicit False) keep the current contract:
    # a fetched page without a price is an error.
    monkeypatch.setattr(
        httpx, "AsyncClient", _fixed_page_client(NO_PRICE_PAGE)
    )
    with pytest.raises(RuntimeError, match="price not found in page"):
        asyncio.run(main.fetch_one_quote("7777", **kwargs))


def test_fetch_one_quote_allow_no_price_returns_none_price(monkeypatch):
    monkeypatch.setattr(
        httpx, "AsyncClient", _fixed_page_client(NO_PRICE_PAGE)
    )
    market, name, price, fields = asyncio.run(
        main.fetch_one_quote("7777", allow_no_price=True)
    )
    assert market == "東証"
    assert name == "テスト候補(株)"
    assert price is None
    assert fields["前日終値"] == 3029.0


def test_fetch_one_quote_allow_no_price_with_price_returns_price(
    monkeypatch
):
    monkeypatch.setattr(
        httpx, "AsyncClient", _fixed_page_client(JP_PAGE)
    )
    market, name, price, fields = asyncio.run(
        main.fetch_one_quote("7777", allow_no_price=True)
    )
    assert price == 1000.0
    assert fields["前日終値"] == 990.0


def test_fetch_one_quote_allow_no_price_zero_price_still_raises(
    monkeypatch
):
    # A non-positive price is abnormal data, not "not displayed":
    # allow_no_price must not let it through.
    monkeypatch.setattr(
        httpx, "AsyncClient", _fixed_page_client(ZERO_PRICE_PAGE)
    )
    with pytest.raises(RuntimeError, match="price not found in page"):
        asyncio.run(main.fetch_one_quote("7777", allow_no_price=True))


def test_fetch_one_quote_allow_no_price_all_404_still_raises(monkeypatch):
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client(fail_codes=("7777",))
    )
    with pytest.raises(RuntimeError, match="銘柄が見つかりませんでした"):
        asyncio.run(main.fetch_one_quote("7777", allow_no_price=True))


# ------------------------------------------------------------- preview


def test_preview_with_current_price_is_not_prev_close(
    client, db, monkeypatch
):
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "テスト候補(株)"
    assert body["close_price"] == 1000.0
    assert body["price_is_prev_close"] is False


def test_preview_no_price_falls_back_to_prev_close(
    client, db, monkeypatch
):
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "テスト候補(株)"
    assert body["close_price"] == 3029.0
    assert body["price_is_prev_close"] is True
    # Preview alone must not register anything.
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0


def test_preview_no_price_no_prev_close_returns_no_price(
    client, db, monkeypatch
):
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_NO_PREV_PAGE)
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "テスト候補(株)"
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False


def test_preview_unknown_code_still_404(client, db, monkeypatch):
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.get("/api/v1/candidates/preview/0000")
    assert r.status_code == 404
    assert r.json()["detail"] == NOT_FOUND_DETAIL


# -------------------------------------------------------- registration


def test_register_with_current_price_is_not_prev_close(
    client, db, monkeypatch
):
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    # 取得価格（1000）は保存されないため、スナップショットが無い
    # 応答価格は一覧と同じ価格なしになる（#441）。
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False


def test_register_no_price_uses_prev_close(client, db, monkeypatch):
    # 前日終値の出所は取り込み済みスナップショット（終値なし）。
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('7777', '2026-11-25', NULL, 3029)")
    db.commit()
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["code"] == "7777"
    assert body["name"] == "テスト候補(株)"
    assert body["close_price"] == 3029.0
    assert body["price_is_prev_close"] is True
    # Registration writes no price store (#441): the seeded snapshot
    # (previous close only) is neither created nor overwritten.
    snaps = db.execute(
        "SELECT close_price, prev_close FROM daily_snapshots"
        " WHERE code='7777'"
    ).fetchall()
    assert len(snaps) == 1
    assert snaps[0]["close_price"] is None
    assert float(snaps[0]["prev_close"]) == 3029
    assert db.execute(
        "SELECT count(*) c FROM candidates WHERE code='7777'"
    ).fetchone()["c"] == 1
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code='7777'"
    ).fetchone()
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"


def test_register_no_price_list_and_update_report_false(
    client, db, monkeypatch
):
    # price_is_prev_close describes the registration fetch only:
    # the list and update responses always answer false.
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('7777', '2026-11-25', NULL, 3029)")
    db.commit()
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    assert r.json()["price_is_prev_close"] is True
    listed = client.get("/api/v1/candidates").json()
    assert [c["code"] for c in listed] == ["7777"]
    assert listed[0]["close_price"] == 3029.0
    assert listed[0]["price_is_prev_close"] is False
    updated = client.put(
        "/api/v1/candidates/7777", json={"memo": "決算を見る"}
    )
    assert updated.status_code == 200
    assert updated.json()["price_is_prev_close"] is False


def test_register_no_price_no_prev_close_registers_without_price(
    client, db, monkeypatch
):
    # 価格が無いこと自体は登録を止める理由にならない
    # （2026-12-20決定）。価格なしで登録し、一覧も価格なし。
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_NO_PREV_PAGE)
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["code"] == "7777"
    assert body["name"] == "テスト候補(株)"
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False
    assert db.execute(
        "SELECT count(*) c FROM candidates WHERE code='7777'"
    ).fetchone()["c"] == 1
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code='7777'"
    ).fetchone()["c"] == 0
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code='7777'"
    ).fetchone()
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    listed = client.get("/api/v1/candidates").json()
    assert [c["code"] for c in listed] == ["7777"]
    assert listed[0]["close_price"] is None


def test_register_unknown_code_still_502_not_registered(
    client, db, monkeypatch
):
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.post("/api/v1/candidates", json={"code": "0000"})
    assert r.status_code == 502
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0


# --------------------------------------------------------- page wording


def _preview_handler(page):
    start = page.index("codeInput.addEventListener")
    end = page.index("getElementById('candidate-form')", start)
    return page[start:end]


def _register_handler(page):
    start = page.index("getElementById('candidate-form')")
    end = page.index("openCandidateEditor", start)
    return page[start:end]


def test_preview_price_label_switches_on_prev_close_flag(
    client, db, monkeypatch
):
    # The register form's name resolution was replaced by
    # GET /api/v1/stocks/resolve/{code}, which returns no price, so
    # the preview area no longer shows a price label at all. The
    # fallback distinction itself still lives in two places, and
    # both are pinned here instead:
    # - the (retained) preview API answers close_price /
    #   price_is_prev_close, switching on whether the current price
    #   was displayed;
    # - the registration result dialog (pinned in detail by
    #   test_register_dialog_mentions_prev_close_on_fallback) is
    #   driven by the same flag in the registration response.
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    body = client.get("/api/v1/candidates/preview/7777").json()
    assert body["close_price"] == 1000.0
    assert body["price_is_prev_close"] is False
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    body = client.get("/api/v1/candidates/preview/7777").json()
    assert body["close_price"] == 3029.0
    assert body["price_is_prev_close"] is True
    page = client.get("/candidates").text
    handler = _register_handler(page)
    assert "price_is_prev_close" in handler
    assert "現在値が表示されていないため、前日終値で登録しました" in handler


def test_preview_error_shows_detail_except_for_404(client, db):
    # The name-resolution handler (formerly the preview handler) no
    # longer special-cases 404: every non-OK response goes through
    # the shared apiFailureMessage helper, which shows the server
    # detail verbatim when one is present (the unified policy) and
    # falls back to the fixed wording only when there is no detail.
    page = client.get("/candidates").text
    handler = _preview_handler(page)
    assert "/api/v1/stocks/resolve/" in handler
    assert "apiFailureMessage(err, r.status" in handler
    assert "銘柄を取得できませんでした" in handler
    assert "r.status === 404" not in handler
    # The helper's contract itself (in the shared base script, which
    # this page includes): a string detail wins over the fallback.
    assert "return body.detail" in page


def test_register_dialog_mentions_prev_close_on_fallback(client, db):
    page = client.get("/candidates").text
    handler = _register_handler(page)
    assert "を登録しました。" in handler
    assert "現在値が表示されていないため、前日終値で登録しました" in handler
    assert "price_is_prev_close" in handler


# --------------------------------------------------- name resolution


def test_buy_name_resolution_no_price_page_succeeds(
    client, db, monkeypatch
):
    # A buy for a code the master does not know, without a supplied
    # name: the name/market fetch must not fail just because the
    # page currently displays no price.
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    r = client.post(
        "/api/v1/buys",
        json={"code": "7777", "avg_price": 900, "shares": 10},
    )
    assert r.status_code == 201
    assert r.json()["name"] == "テスト候補(株)"
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code='7777'"
    ).fetchone()
    assert stock is not None
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    row = db.execute("SELECT name FROM buy_lots").fetchone()
    assert row["name"] == "テスト候補(株)"


def test_buy_name_resolution_fetch_failure_still_502(
    client, db, monkeypatch
):
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.post(
        "/api/v1/buys",
        json={"code": "0000", "avg_price": 900, "shares": 10},
    )
    assert r.status_code == 502
    assert db.execute("SELECT count(*) c FROM buy_lots").fetchone()["c"] == 0
    assert db.execute("SELECT count(*) c FROM stocks").fetchone()["c"] == 0


def test_holding_create_no_price_page_succeeds(client, db, monkeypatch):
    _seed_broker(db)
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    r = client.post(
        "/api/v1/holdings",
        json={
            "code": "7777",
            "broker": "テスト証券",
            "account_type": "特定",
            "avg_price": 800,
            "shares": 100,
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["code"] == "7777"
    assert body["name"] == "テスト候補(株)"
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code='7777'"
    ).fetchone()
    assert stock is not None
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    holding = db.execute(
        "SELECT * FROM holdings WHERE code='7777'"
    ).fetchone()
    assert holding is not None
    assert holding["shares"] == 100


def test_holding_create_fetch_failure_still_502(client, db, monkeypatch):
    _seed_broker(db)
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.post(
        "/api/v1/holdings",
        json={
            "code": "0000",
            "broker": "テスト証券",
            "account_type": "特定",
            "avg_price": 800,
            "shares": 100,
        },
    )
    assert r.status_code == 502
    assert db.execute("SELECT count(*) c FROM holdings").fetchone()["c"] == 0
    assert db.execute("SELECT count(*) c FROM stocks").fetchone()["c"] == 0


def test_import_unknown_code_no_price_page_succeeds(
    client, db, monkeypatch
):
    _seed_broker(db)
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    data = _csv(["7777,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 1
    assert body["failed"] == 0
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code='7777'"
    ).fetchone()
    assert stock is not None
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    holding = db.execute(
        "SELECT * FROM holdings WHERE code='7777'"
    ).fetchone()
    assert holding is not None
    assert holding["shares"] == 100


def test_import_unknown_code_fetch_failure_still_fails_row(
    client, db, monkeypatch
):
    _seed_broker(db)
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    data = _csv(["0000,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 0
    assert body["failed"] == 1
    assert body["failures"][0]["row"] == 2
    assert db.execute(
        "SELECT count(*) c FROM stocks WHERE code='0000'"
    ).fetchone()["c"] == 0
    assert db.execute("SELECT count(*) c FROM holdings").fetchone()["c"] == 0
