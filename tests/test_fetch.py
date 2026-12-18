"""夜間バッチ（fetch_all）の通しテスト（#502で組み替え）。

fetch_all は銘柄ごとの外部ページ取得をやめ、J-Quants蓄積分の
反映（解析用DBは conftest がテストDBへ向ける）と日経平均の
Yahoo取得だけを行う。ここでは run 記録・ロック・日経スナップ
ショット・失敗分離を固定する。J-Quants反映そのものの検証は
tests/test_jquants_unify_502.py にある。

make_fake_client / JP_PAGE は登録系テストの銘柄解決差し替え
（conftest）が読むフェイクページとして残す。
"""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import main
from conftest import FROZEN_FETCH_TIME, freeze_fetch_time
from test_parse import INDEX_PAGE, JP_PAGE

class FakeResponse:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.text = text


def _titled_jp_page(code, name):
    """JP_PAGE with a Yahoo-style <title> carrying the company name,
    in the '社名【コード】：株価・株式情報' form of the live pages."""
    title = (
        f"<title>{name}【{code}】：株価・株式情報"
        " - Yahoo!ファイナンス</title>"
    )
    return JP_PAGE.replace(
        "<html><body>", f"<html><head>{title}</head><body>", 1
    )


def make_fake_client(fail_codes=(), empty_codes=(), index_mode="ok", names=None):
    class FakeAsyncClient:
        def __init__(self, headers=None, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            if "998407" in url:
                if index_mode == "http404":
                    return FakeResponse(404, "not found")
                if index_mode == "noprice":
                    return FakeResponse(200, "<html><body></body></html>")
                return FakeResponse(200, INDEX_PAGE)
            for code in fail_codes:
                if f"/{code}." in url:
                    return FakeResponse(404, "not found")
            for code in empty_codes:
                if f"/{code}." in url:
                    # 200 but no price board: the parse yields no price.
                    return FakeResponse(200, "<html><body></body></html>")
            if names:
                for code, name in names.items():
                    if f"/{code}." in url:
                        return FakeResponse(200, _titled_jp_page(code, name))
            return FakeResponse(200, JP_PAGE)

    return FakeAsyncClient


@pytest.fixture()
def fake_fetch(monkeypatch):
    freeze_fetch_time(monkeypatch)

    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    main._fetch_lock = asyncio.Lock()

    def install(**kwargs):
        monkeypatch.setattr(
            main.httpx, "AsyncClient", make_fake_client(**kwargs)
        )

    return install


def _seed_two_stocks(db):
    for code, market in [("9999", "東証"), ("8888", "名証")]:
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)",
            (code, f"銘柄{code}", market),
        )
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, '特定', 800, 100)",
            (code,),
        )
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast, dividend_auto)"
        " VALUES ('9999', 40, 40)"
    )
    db.commit()


def _snap_date_today():
    # The fetch time is frozen (see the fake_fetch fixture), and a
    # fetch after the close belongs to that trading day itself.
    return FROZEN_FETCH_TIME.date()


def test_fetch_now_endpoint_schedules_manual_fetch(client, monkeypatch):
    calls = []

    async def fake_fetch_all(note="manual"):
        calls.append(note)

    monkeypatch.setattr(main, "fetch_all", fake_fetch_all)
    r = client.post("/fetch", follow_redirects=False)
    assert r.status_code == 303
    assert calls == ["manual"]


def test_fetch_all_skips_when_locked(db, fake_fetch):
    _seed_two_stocks(db)
    fake_fetch()

    async def held():
        lock = asyncio.Lock()
        await lock.acquire()
        main._fetch_lock = lock
        await main.fetch_all("manual")

    asyncio.run(held())
    assert db.execute("SELECT count(*) c FROM fetch_runs").fetchone()["c"] == 0


def test_finish_run_records_error_note(db):
    run_id = db.execute(
        "INSERT INTO fetch_runs(started_at, note) VALUES (now(), 'batch')"
        " RETURNING id"
    ).fetchone()["id"]
    db.commit()
    asyncio.run(main._finish_run(run_id, 3, 1, "Boom"))
    run = db.execute(
        "SELECT * FROM fetch_runs WHERE id = %s", (run_id,)
    ).fetchone()
    assert run["finished_at"] is not None
    assert run["ok_count"] == 3
    assert run["ng_count"] == 1
    assert run["note"] == "batch / Boom"


def test_finish_run_without_error_keeps_note(db):
    # Regression: a clean run (first_error=None) must still record its
    # completion. The un-cast `CASE WHEN %s IS NULL` made PostgreSQL
    # reject the parameter type and the run stayed "running" forever.
    run_id = db.execute(
        "INSERT INTO fetch_runs(started_at, note) VALUES (now(), 'batch')"
        " RETURNING id"
    ).fetchone()["id"]
    db.commit()
    asyncio.run(main._finish_run(run_id, 63, 0, None))
    run = db.execute(
        "SELECT * FROM fetch_runs WHERE id = %s", (run_id,)
    ).fetchone()
    assert run["finished_at"] is not None
    assert run["ok_count"] == 63
    assert run["note"] == "batch"


def test_finish_run_gives_up_after_retries(db, monkeypatch):
    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    def broken_db():
        raise RuntimeError("db down")

    monkeypatch.setattr(main, "db", broken_db)
    # Must not raise: it logs and gives up after 3 attempts.
    asyncio.run(main._finish_run(999, 1, 0, None))


def test_lifespan_closes_stale_runs(db):
    db.execute(
        "INSERT INTO fetch_runs(started_at, note) VALUES (now(), 'batch')"
    )
    db.commit()
    with TestClient(main.app) as client:
        assert client.get("/healthz").status_code == 200
    run = db.execute("SELECT * FROM fetch_runs").fetchone()
    assert run["finished_at"] is not None
    assert "interrupted (closed at startup)" in run["note"]


_N225_SNAPSHOT = {
    "close_price": 58644.63,
    "prev_close": 57011.62,
    "open_price": None,
    "day_high": None,
    "day_low": None,
    "volume": None,
    "market_cap_m": None,
    "dividend_forecast": None,
    "dividend_yield": None,
    "per": None,
    "pbr": None,
}


def _assert_snapshot(row, expected):
    assert row is not None
    for column, want in expected.items():
        got = row[column]
        if want is None:
            assert got is None, column
        elif column == "volume":
            assert got == want, column
        else:
            assert float(got) == want, column


def _snapshot_of(db, code):
    return db.execute(
        "SELECT * FROM daily_snapshots WHERE code = %s AND snap_date = %s",
        (code, _snap_date_today()),
    ).fetchone()


class _SnapshotClient:
    """Serves one fixed page for every stock and one for the Nikkei."""

    def __init__(self, stock_page, index_page, headers=None, timeout=None):
        self.stock_page = stock_page
        self.index_page = index_page

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url):
        if "998407" in url:
            return FakeResponse(200, self.index_page)
        return FakeResponse(200, self.stock_page)


def _install_snapshot_client(monkeypatch, stock_page, index_page):
    monkeypatch.setattr(
        main.httpx,
        "AsyncClient",
        lambda **kw: _SnapshotClient(stock_page, index_page, **kw),
    )


def _index_page(price, prev_close, open_price, day_high, day_low, volume):
    """A Nikkei page in the INDEX_PAGE structure (common price board
    plus a data list) with a full field set. Values are the literal
    page texts; None renders as "---" (absent from the parse)."""

    def item(name, value):
        body = (
            f'<span class="_StyledNumber__value_2">{value}</span>'
            if value is not None
            else "---"
        )
        return (
            '<dt class="_DataListItem__term_a">'
            f'<span class="_DataListItem__name_b">{name}</span></dt>'
            f"<dd>{body}</dd>"
        )

    return (
        "<html><body>"
        '<div class="_CommonPriceBoard__price_y">'
        f'<span class="_StyledNumber__value_9">{price}</span></div>'
        "<dl>"
        + item("前日終値", prev_close)
        + item("始値", open_price)
        + item("高値", day_high)
        + item("安値", day_low)
        + item("出来高", volume)
        + "</dl></body></html>"
    )


def test_fetch_all_snapshot_nikkei_columns_and_last_write_wins(
    db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    fake_fetch()  # patches sleep and the lock; client replaced below

    # The index path stores the OHLC values it parsed, but the other
    # value columns stay NULL even though the page carries a volume:
    # the N225 upsert writes NULL for them literally.
    _install_snapshot_client(
        monkeypatch,
        JP_PAGE,
        _index_page(
            "58,644.63", "57,011.62", "57,500", "58,900", "57,200",
            "1,234,567",
        ),
    )
    asyncio.run(main.fetch_all("batch"))
    _assert_snapshot(
        _snapshot_of(db, "N225"),
        {
            **_N225_SNAPSHOT,
            "open_price": 57500.0,
            "day_high": 58900.0,
            "day_low": 57200.0,
        },
    )

    _install_snapshot_client(
        monkeypatch,
        JP_PAGE,
        _index_page(
            "59,100.25", "58,644.63", "58,700", "59,300", "58,500",
            "2,345,678",
        ),
    )
    asyncio.run(main.fetch_all("batch"))

    rows = db.execute(
        "SELECT * FROM daily_snapshots WHERE code = 'N225'"
    ).fetchall()
    assert len(rows) == 1
    _assert_snapshot(
        rows[0],
        {
            **_N225_SNAPSHOT,
            "close_price": 59100.25,
            "prev_close": 58644.63,
            "open_price": 58700.0,
            "day_high": 59300.0,
            "day_low": 58500.0,
        },
    )
    # Stock snapshots are not written by the batch any more.
    assert _snapshot_of(db, "9999") is None

def test_fetch_all_success_with_empty_accumulation(db, fake_fetch):
    # 蓄積が空でも対象は ok として記録され、日経スナップショット
    # だけが書かれる（株価は相場表取り込みが正）。
    _seed_two_stocks(db)
    fake_fetch()
    asyncio.run(main.fetch_all("batch"))
    run = db.execute("SELECT * FROM fetch_runs").fetchone()
    assert run["finished_at"] is not None
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0
    assert run["done_count"] == 2
    codes = db.execute(
        "SELECT code FROM daily_snapshots ORDER BY code").fetchall()
    assert [c["code"] for c in codes] == ["N225"]
    # 蓄積に無い配当は消さない
    row = db.execute(
        "SELECT dividend_forecast FROM dividend_benefits"
        " WHERE code = '9999'").fetchone()
    assert float(row["dividend_forecast"]) == 40.0


@pytest.mark.parametrize("index_mode", ["http404", "noprice"])
def test_fetch_all_nikkei_failure_does_not_affect_apply(
        db, fake_fetch, index_mode):
    _seed_two_stocks(db)
    fake_fetch(index_mode=index_mode)
    asyncio.run(main.fetch_all("batch"))
    run = db.execute("SELECT * FROM fetch_runs").fetchone()
    assert run["finished_at"] is not None
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots").fetchone()["c"] == 0


def test_fetch_all_analysis_db_unavailable_counts_ng(db, fake_fetch,
                                                    monkeypatch):
    # 解析用DBが使えない場合は全件失敗として記録し、日経平均の
    # 取得は続ける。
    _seed_two_stocks(db)
    fake_fetch()
    from app import fetch_service

    def broken_factory():
        raise RuntimeError("解析用DBへ接続できませんでした")

    monkeypatch.setattr(
        fetch_service, "_analysis_db_factory", lambda: broken_factory)
    asyncio.run(main.fetch_all("batch"))
    run = db.execute("SELECT * FROM fetch_runs").fetchone()
    assert run["finished_at"] is not None
    assert run["ok_count"] == 0
    assert run["ng_count"] == 2
    assert "解析用DB" in run["note"]
    codes = db.execute(
        "SELECT code FROM daily_snapshots ORDER BY code").fetchall()
    assert [c["code"] for c in codes] == ["N225"]



def _quote_page(price, prev_close, open_price, day_high, day_low, volume):
    """A quote page in the real structure (_CommonPriceBoard__price_
    board plus a data list). Values are the literal page texts;
    None renders as "---" (the field is then absent from the parse)."""

    def item(name, value):
        body = (
            f'<span class="_StyledNumber__value_2">{value}</span>'
            if value is not None
            else "---"
        )
        return (
            '<dt class="_DataListItem__term_a">'
            f'<span class="_DataListItem__name_b">{name}</span></dt>'
            f"<dd>{body}</dd>"
        )

    return (
        "<html><body>"
        '<div class="_PriceBoardMenu__menu_a">メニュー</div>'
        '<div class="_CommonPriceBoard__price_b">'
        f'<span class="_StyledNumber__value_1">{price}</span></div>'
        "<dl>"
        + item("前日終値", prev_close)
        + item("始値", open_price)
        + item("高値", day_high)
        + item("安値", day_low)
        + item("出来高", volume)
        + "</dl></body></html>"
    )

