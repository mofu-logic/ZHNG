"""夜間バッチ（fetch_all）の通しテスト（#502で組み替え）。

fetch_all は銘柄ごとの外部ページ取得をやめ、J-Quants蓄積分の
反映（解析用DBは conftest がテストDBへ向ける）だけを行う
（日経平均の Yahoo 取得は Issue #502 で削除）。ここでは run
記録・ロック・スナップショットを書かないこと・失敗分離を
固定する。J-Quants反映そのものの検証は
tests/test_jquants_unify_502.py にある。

make_fake_client / JP_PAGE は登録系テストの銘柄解決差し替え
（conftest）が読むフェイクページとして残す。
"""
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from conftest import freeze_fetch_time, seed_dividend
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
            httpx, "AsyncClient", make_fake_client(**kwargs)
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
        "INSERT INTO dividend_benefits(code) VALUES ('9999')")
    db.commit()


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


def test_fetch_all_writes_no_daily_snapshot(db, fake_fetch):
    # 株価スナップショットは株式相場表取り込みが正で、バッチは
    # 日次スナップショットを書かない（日経平均も取得しない）。
    _seed_two_stocks(db)
    fake_fetch()
    asyncio.run(main.fetch_all("batch"))
    asyncio.run(main.fetch_all("batch"))
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots").fetchone()["c"] == 0


def test_fetch_all_success_with_empty_accumulation(db, fake_fetch):
    # 蓄積が空でも対象は ok として記録され、スナップショットは
    # 書かれない（株価は相場表取り込みが正）。
    _seed_two_stocks(db)
    seed_dividend(db, "9999", 40)
    db.commit()
    fake_fetch()
    asyncio.run(main.fetch_all("batch"))
    run = db.execute("SELECT * FROM fetch_runs").fetchone()
    assert run["finished_at"] is not None
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0
    assert run["done_count"] == 2
    codes = db.execute(
        "SELECT code FROM daily_snapshots ORDER BY code").fetchall()
    # シードした配当の行だけが残り、新しい行は書かれない
    assert [c["code"] for c in codes] == ["9999"]
    # 蓄積に無い配当は消さない
    row = db.execute(
        "SELECT dividend_forecast FROM daily_snapshots"
        " WHERE code = '9999'").fetchone()
    assert float(row["dividend_forecast"]) == 40.0


def test_fetch_all_analysis_db_unavailable_counts_ng(db, fake_fetch,
                                                    monkeypatch):
    # 解析用DBが使えない場合は全件失敗として記録する。
    # スナップショットは書かれない。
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
    assert [c["code"] for c in codes] == []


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

