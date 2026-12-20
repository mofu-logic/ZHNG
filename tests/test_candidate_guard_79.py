"""Pre-save plausibility guard on the candidate paths (Issue #79).

The nightly batch path already guards every quote before storing it:
``fetch_service._quote_rejection(price, fields)`` returns a reason
when the parsed quote cannot be a real close, and ``fetch_all``
treats such a code as failed (nothing is stored). The batch
conditions are:

- price equals the volume ("price equals volume")
- open / high / low / volume are all missing
  ("open/high/low/volume all missing")
- price is outside [day_low, day_high] when both are present
  ("price outside the day range")
- abs(price / prev_close - 1) > 0.30 when prev_close > 0
  ("move vs previous close exceeds 30%")

The rejection in the batch path is raised as
``RuntimeError(f"implausible quote rejected: {rejection}")``.

Decided spec for the candidate paths (Issue #79, J1-J3, 2026-12-03):

- J1: a guard condition applies only when its target is saved or
  used on that path. The candidate preview / registration paths use
  only market, name and price, so the "open/high/low/volume all
  missing" condition (whose targets are not saved there) does NOT
  apply on the candidate paths. The price-plausibility conditions
  (price equals volume, price outside the day range, move vs
  previous close over 30%) DO apply, including to the previous-close
  fallback price of #176.
- J2: the guard lives on the candidate-path side. Name-resolution
  only routes that also use ``fetch_one_quote`` (holdings create,
  trade registration, import) are NOT affected.
- J3: a rejection follows the routes' existing RuntimeError
  mapping: preview 404 "銘柄が見つかりませんでした", registration
  502 "銘柄情報を取得できませんでした: ..." with
  "implausible quote rejected" in the detail, and nothing stored.

Each implausible page below is built (with the ``_quote_page``
builder from test_fetch) so that exactly one applicable guard
condition trips.
"""
import pytest
from test_fetch import _quote_page, make_fake_client

from app import main

_TITLE = (
    "<html><head><title>"
    + "テスト候補(株)" + "【" + "7777" + "】"
    + "：株価・株式情報 - Yahoo!ファイナンス</title></head>"
)


def _named_page(page):
    """The quote page for code 7777, with a parseable stock name."""
    return page.replace("<html>", _TITLE, 1)


def _named_page_client(page):
    """make_fake_client variant serving `page` for code 7777 only,
    in the shape of test_candidates._named_fake_client."""
    base = make_fake_client()

    class NamedPageClient(base):
        async def get(self, url):
            r = await super().get(url)
            if "/7777." in url and r.status_code == 200:
                return type(r)(200, _named_page(page))
            return r

    return NamedPageClient


# Pages in which exactly one applicable guard condition trips. The
# values mirror the batch-path cases in test_fetch.py. The batch
# "open/high/low/volume all missing" condition is deliberately not
# here: per J1 it does not apply on the candidate paths (see
# OHLC_VOLUME_ALL_MISSING_PAGE below, pinned as a success).
IMPLAUSIBLE_PAGES = {
    # price == volume; inside the day range, +2.9% vs prev close.
    "price_equals_volume": _quote_page(
        "123,456", "120,000", "121,000", "125,000", "119,000", "123,456"
    ),
    # Price below the day low; equal to the prev close (move 0%).
    "price_outside_day_range": _quote_page(
        "1,477", "1,477", "1,500", "1,513", "1,480", "957,600"
    ),
    # +102% vs the previous close; inside the day range, not volume.
    "move_exceeds_30_percent": _quote_page(
        "2,000", "990", "1,995", "2,010", "1,985", "123,456"
    ),
}

# A price is on the board but open/high/low/volume are all "---";
# price equals the prev close so no price-plausibility condition
# trips. Per J1 the all-missing condition does not apply on the
# candidate paths (those fields are not saved there), so this page
# must succeed on both candidate routes.
OHLC_VOLUME_ALL_MISSING_PAGE = _quote_page(
    "3,029", "3,029", None, None, None, None
)

# No current price ("---" board): the #176 fallback price is the
# previous close (123,456), which equals the volume, so condition 1
# trips for the substituted price. The substituted price is inside
# the day range and equal to the previous close itself, so no other
# price-plausibility condition trips.
NO_PRICE_FALLBACK_EQUALS_VOLUME_PAGE = _quote_page(
    "---", "123,456", "121,000", "125,000", "119,000", "123,456"
)

# A fully plausible quote: +1.0% vs prev close, inside the day range.
PLAUSIBLE_PAGE = _quote_page(
    "1,000", "990", "995", "1,010", "985", "123,456"
)
# Exactly +30.0% vs the previous close: the guard trips only above
# 30% (strict >), and the threshold itself is out of scope (#86).
AT_THRESHOLD_PAGE = _quote_page(
    "1,300", "1,000", "1,295", "1,310", "1,285", "123,456"
)
# No current price ("---" board) but a complete, plausible field set
# for the previous close: the #176 fallback price passes every
# applicable guard condition, so the fallback must succeed.
NO_PRICE_PLAUSIBLE_FIELDS_PAGE = _quote_page(
    "---", "1,000", "995", "1,010", "985", "123,456"
)


# ------------------------------------------------------------ preview


@pytest.mark.parametrize("case", sorted(IMPLAUSIBLE_PAGES))
def test_preview_rejects_implausible_quote(client, db, monkeypatch, case):
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(IMPLAUSIBLE_PAGES[case]),
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 404
    assert r.json()["detail"] == "銘柄が見つかりませんでした"
    # Preview alone must not register anything.
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code='7777'"
    ).fetchone()["c"] == 0


# ------------------------------------------------------- registration


@pytest.mark.parametrize("case", sorted(IMPLAUSIBLE_PAGES))
def test_register_rejects_implausible_quote_not_stored(
    client, db, monkeypatch, case
):
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(IMPLAUSIBLE_PAGES[case]),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert detail.startswith("銘柄情報を取得できませんでした")
    # Same treatment as the batch path: the rejection is surfaced as
    # an implausible-quote rejection, not a generic fetch failure.
    assert "implausible quote rejected" in detail
    # Nothing is registered and nothing is stored.
    assert db.execute(
        "SELECT count(*) c FROM candidates WHERE code='7777'"
    ).fetchone()["c"] == 0
    assert db.execute(
        "SELECT count(*) c FROM stocks WHERE code='7777'"
    ).fetchone()["c"] == 0
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code='7777'"
    ).fetchone()["c"] == 0


# --------------------------------- prev-close fallback price guard


def test_preview_rejects_implausible_prev_close_fallback(
    client, db, monkeypatch
):
    # J1: the price-plausibility conditions also apply to the #176
    # fallback price. Here the previous close equals the volume.
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(NO_PRICE_FALLBACK_EQUALS_VOLUME_PAGE),
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 404
    assert r.json()["detail"] == "銘柄が見つかりませんでした"
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code='7777'"
    ).fetchone()["c"] == 0


def test_register_rejects_implausible_prev_close_fallback_not_stored(
    client, db, monkeypatch
):
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(NO_PRICE_FALLBACK_EQUALS_VOLUME_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert detail.startswith("銘柄情報を取得できませんでした")
    assert "implausible quote rejected" in detail
    assert db.execute(
        "SELECT count(*) c FROM candidates WHERE code='7777'"
    ).fetchone()["c"] == 0
    assert db.execute(
        "SELECT count(*) c FROM stocks WHERE code='7777'"
    ).fetchone()["c"] == 0
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code='7777'"
    ).fetchone()["c"] == 0


# ------------------------------------------- plausible quotes (guard)


def test_preview_plausible_quote_still_succeeds(client, db, monkeypatch):
    monkeypatch.setattr(
        main.httpx, "AsyncClient", _named_page_client(PLAUSIBLE_PAGE)
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "テスト候補(株)"
    assert body["close_price"] == 1000.0
    assert body["price_is_prev_close"] is False


def test_register_plausible_quote_still_succeeds(client, db, monkeypatch):
    monkeypatch.setattr(
        main.httpx, "AsyncClient", _named_page_client(PLAUSIBLE_PAGE)
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    # 登録は価格を保存しない（#441）ため、スナップショットが無い
    # 場合は応答価格も一覧と同じ価格なしになる。
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code='7777'"
    ).fetchone()["c"] == 0


def test_preview_move_exactly_30_percent_still_succeeds(
    client, db, monkeypatch
):
    # The guard condition is a strict > 0.30 (see _quote_rejection);
    # exactly +30% is a legitimate (limit-up) move, not a rejection.
    monkeypatch.setattr(
        main.httpx, "AsyncClient", _named_page_client(AT_THRESHOLD_PAGE)
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    assert r.json()["close_price"] == 1300.0


def test_prev_close_fallback_with_plausible_fields_still_succeeds(
    client, db, monkeypatch
):
    # #176 fallback: no current price, previous close stands in.
    # Every applicable guard condition passes for the substituted
    # price on this page, so the fallback succeeds.
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(NO_PRICE_PLAUSIBLE_FIELDS_PAGE),
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    body = r.json()
    assert body["close_price"] == 1000.0
    assert body["price_is_prev_close"] is True


# --------------------------- all-missing fields (J1: not applicable)


def test_preview_ohlc_volume_all_missing_still_succeeds(
    client, db, monkeypatch
):
    # J1: open/high/low/volume are not saved on the candidate paths,
    # so their all-missing condition does not apply there. A board
    # price equal to the previous close must be accepted as-is.
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(OHLC_VOLUME_ALL_MISSING_PAGE),
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    body = r.json()
    assert body["close_price"] == 3029.0
    assert body["price_is_prev_close"] is False


def test_register_ohlc_volume_all_missing_still_succeeds(
    client, db, monkeypatch
):
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(OHLC_VOLUME_ALL_MISSING_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    # 取得価格は保存されないため、応答は一覧と同じ価格なし（#441）。
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code='7777'"
    ).fetchone()["c"] == 0


# --------------------- name-resolution routes (J2: not affected)


def _seed_broker(db, name="テスト証券"):
    # Issue #520: 手動追加は登録済み証券会社の指定が必須。
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def test_holding_create_name_resolution_ignores_implausible_price(
    client, db, monkeypatch
):
    _seed_broker(db)
    # J2: POST /api/v1/holdings for an unknown code uses
    # fetch_one_quote for name/market resolution only; the price is
    # not used there, so an implausible price must not block it.
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(IMPLAUSIBLE_PAGES["price_equals_volume"]),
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
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    assert db.execute(
        "SELECT count(*) c FROM holdings WHERE code='7777'"
    ).fetchone()["c"] == 1
