"""Issue #137: trading calendar, fetch window, and snapshot dating.

Behavioural specification, written before the implementation:

1. A trading-day calendar: exchange holidays are weekends, national
   holidays (from the Cabinet Office CSV, stored in the DB and
   refreshed at the nightly batch about once a year) and Dec 31-Jan 3.
   While stored holidays exist they decide; with no stored data at
   all, weekends alone decide. A failed yearly holiday refresh is
   announced on the summary page until a refresh succeeds.
2. fetch_all (batch and manual alike) starts at any time,
   including trading-day market hours (09:00-15:30). The former
   market-hours refusal protected the Nikkei intraday value from
   being stored as the close; with the Nikkei fetch removed
   (#502) the batch only applies J-Quants accumulations, so the
   refusal is abolished. The former estimate-overrun refusal was
   likewise removed with the per-stock Yahoo fetch (#502).
3. The batch still refreshes the holiday CSV about once a year;
   a failed refresh is announced on the summary page until a
   refresh succeeds (item 1).
4. The batch writes no daily_snapshots (stock snapshots come
   from the quotation import).
5. Candidate registration fetches a quote immediately and saves
   the resolved dividend and indicators into daily_snapshots
   (#577: the snapshot is the display master data), but writes
   no price store (#441: the current price is read from the
   quotation-imported snapshot, so the saved row has no close);
   name resolution (GET /api/v1/stocks/resolve/{code}) saves
   nothing.

Time is frozen by replacing the ``datetime`` class of the two modules
that own the existing entry points (app.fetch_service for fetch_all,
app.main for the candidate API), the same pattern as
tests/test_remove_fetch_start_time_637.py. The holiday CSV is served (or failed)
by the fake httpx client, like the Yahoo pages in test_fetch.py.

NOTE on ordering: the holiday-failure test must run before any test
that successfully loads the holiday CSV in this file, because the
stored holidays are not part of conftest's truncated TABLES.
"""
import asyncio
from datetime import date, datetime

import httpx
import pytest

from app import main
from app.config import JST
from conftest import freeze_fetch_time
from test_candidates import _named_fake_client
from test_fetch import FakeResponse, _seed_two_stocks, make_fake_client

# 2026-11-25 is a Wednesday and an ordinary trading day; 2026-11-23
# (Monday) is a national holiday (Labor Thanksgiving Day), so the
# previous trading day before Tuesday 2026-11-24 is Friday 2026-11-20.
WED = date(2026, 11, 25)
HOLIDAY_MON = date(2026, 11, 23)
PREV_FRIDAY = date(2026, 11, 20)

HOLIDAY_CSV = (
    "国民の祝日・休日月日,国民の祝日・休日名称\n"
    "2026/1/1,元日\n"
    "2026/1/12,成人の日\n"
    "2026/5/4,みどりの日\n"
    "2026/5/5,こどもの日\n"
    "2026/11/23,勤労感謝の日\n"
    "2027/1/1,元日\n"
    "2027/1/11,成人の日\n"
)

def _at(d, hour, minute=0):
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=JST)


class CsvResponse(FakeResponse):
    """A holiday-CSV response carrying both text and shift_jis bytes."""

    def __init__(self, status_code=200, text=""):
        super().__init__(status_code, text)
        self.content = text.encode("shift_jis", errors="replace")


def make_holiday_client(mode="ok"):
    """Fake httpx client: Yahoo pages as in test_fetch, plus the
    Cabinet Office holiday CSV. Returns (client class, request log)."""
    requests = []
    base = make_fake_client()

    class HolidayClient(base):
        async def get(self, url):
            if "cao.go.jp" in url:
                requests.append(url)
                if mode == "ok":
                    return CsvResponse(200, HOLIDAY_CSV)
                return CsvResponse(500, "error")
            return await super().get(url)

    return HolidayClient, requests


@pytest.fixture()
def fake_fetch(monkeypatch):
    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    main._fetch_lock = asyncio.Lock()

    def install(client_class=None, **kwargs):
        cls = client_class or make_fake_client(**kwargs)
        monkeypatch.setattr(httpx, "AsyncClient", cls)

    return install


def _only_run(db):
    runs = db.execute("SELECT * FROM fetch_runs ORDER BY id").fetchall()
    assert len(runs) == 1
    return runs[0]


# --- 2. Market hours no longer refuse the fetch ----------------------


@pytest.mark.parametrize("hour,minute", [(9, 0), (12, 0), (15, 29)])
def test_fetch_all_starts_during_market_hours(
    db, fake_fetch, monkeypatch, hour, minute
):
    _seed_two_stocks(db)
    fake_fetch()
    freeze_fetch_time(monkeypatch, _at(WED, hour, minute))
    asyncio.run(main.fetch_all("batch"))
    run = _only_run(db)
    assert run["total_count"] == 2
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0


def test_fetch_all_starts_for_manual_during_market_hours(
    db, fake_fetch, monkeypatch
):
    # Manual fetches start during market hours exactly like the batch.
    _seed_two_stocks(db)
    fake_fetch()
    freeze_fetch_time(monkeypatch, _at(WED, 10, 0))
    asyncio.run(main.fetch_all("manual"))
    run = _only_run(db)
    assert run["total_count"] == 2
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0


@pytest.mark.parametrize(
    "moment",
    [
        _at(WED, 15, 30),  # the close itself: the market is over
        _at(date(2026, 11, 28), 10, 0),  # Saturday: not a trading day
        _at(date(2026, 12, 31), 10, 0),  # year-end closure (Dec 31)
    ],
)
def test_fetch_all_starts_outside_market_hours(
    db, fake_fetch, monkeypatch, moment
):
    _seed_two_stocks(db)
    fake_fetch()
    freeze_fetch_time(monkeypatch, moment)
    asyncio.run(main.fetch_all("batch"))
    run = _only_run(db)
    assert run["total_count"] == 2
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0


# --- 3. No refusal is displayed any more ----------------------------


# --- 3. Refusal displays ------------------------------------------------


def test_summary_shows_no_market_open_refusal(
    client, db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    fake_fetch()
    freeze_fetch_time(monkeypatch, _at(WED, 10, 0))
    asyncio.run(main.fetch_all("batch"))
    page = client.get("/summary").text
    assert "市場が開いているため取得を開始しませんでした" not in page




def test_data_page_manual_fetch_during_market_hours_runs(
    client, db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    fake_fetch()
    freeze_fetch_time(monkeypatch, _at(WED, 10, 0))
    r = client.post("/fetch", follow_redirects=False)
    assert r.status_code == 303
    # The manual fetch ran instead of being refused.
    run = _only_run(db)
    assert run["total_count"] == 2
    assert run["ok_count"] == 2
    page = client.get("/data").text
    assert "市場が開いているため取得を開始しませんでした" not in page


# --- 1. Holiday CSV failure (before any successful load, see header) ---


def test_holiday_fetch_failure_announced_on_summary_until_success(
    client, db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    failing_client, requests = make_holiday_client(mode="fail")
    fake_fetch(client_class=failing_client)
    freeze_fetch_time(monkeypatch, _at(WED, 1, 0))
    asyncio.run(main.fetch_all("batch"))
    # The batch itself still ran (weekend-only fallback judgement).
    run = _only_run(db)
    assert run["ok_count"] == 2
    assert requests, "the batch never tried to fetch the holiday CSV"
    page = client.get("/summary").text
    assert "祝日" in page
    assert "失敗" in page

    # It keeps showing until a refresh succeeds...
    page = client.get("/summary").text
    assert "祝日" in page and "失敗" in page

    # ...and disappears once a later batch fetches the CSV fine.
    ok_client, _ = make_holiday_client(mode="ok")
    fake_fetch(client_class=ok_client)
    freeze_fetch_time(monkeypatch, _at(date(2026, 11, 26), 1, 0))
    asyncio.run(main.fetch_all("batch"))
    page = client.get("/summary").text
    assert "祝日" not in page


def test_batch_runs_when_holiday_csv_unavailable(
    db, fake_fetch, monkeypatch
):
    # No holiday data has ever been stored and the CSV is down: the
    # batch still runs (the trading-day judgement no longer gates
    # the fetch start).
    _seed_two_stocks(db)
    failing_client, _ = make_holiday_client(mode="fail")
    fake_fetch(client_class=failing_client)
    freeze_fetch_time(monkeypatch, _at(HOLIDAY_MON, 10, 0))
    asyncio.run(main.fetch_all("batch"))
    run = _only_run(db)
    assert run["total_count"] == 2
    assert run["ok_count"] == 2


# --- 1. Holiday CSV: fetch at the batch, reuse, stored data -------------


def test_holiday_csv_fetched_at_batch_and_not_refetched_while_fresh(
    db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    ok_client, requests = make_holiday_client(mode="ok")
    fake_fetch(client_class=ok_client)
    freeze_fetch_time(monkeypatch, _at(PREV_FRIDAY, 1, 0))
    asyncio.run(main.fetch_all("batch"))
    assert len(requests) >= 1, "the batch never fetched the holiday CSV"
    fetched = len(requests)
    # The next night's batch reuses the stored holidays (the refresh
    # is yearly, not nightly).
    freeze_fetch_time(monkeypatch, _at(date(2026, 11, 21), 1, 0))
    asyncio.run(main.fetch_all("batch"))
    assert len(requests) == fetched


def test_stored_holidays_make_holiday_a_non_trading_day(
    db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    ok_client, _ = make_holiday_client(mode="ok")
    fake_fetch(client_class=ok_client)
    # Load the holidays via Friday night's batch.
    freeze_fetch_time(monkeypatch, _at(PREV_FRIDAY, 1, 0))
    asyncio.run(main.fetch_all("batch"))
    db.execute("DELETE FROM fetch_runs")
    db.execute("DELETE FROM daily_snapshots")
    db.commit()
    # The stored holidays stay loaded for the trading-day judgement
    # (quotation import), and the batch runs on the holiday too.
    # It writes no daily snapshots.
    freeze_fetch_time(monkeypatch, _at(HOLIDAY_MON, 10, 0))
    asyncio.run(main.fetch_all("batch"))
    run = _only_run(db)
    assert run["ok_count"] == 2
    assert db.execute(
        "SELECT count(*) c FROM trading_holidays"
        " WHERE holiday_date = %s", (HOLIDAY_MON,)
    ).fetchone()["c"] == 1
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots").fetchone()["c"] == 0


# --- 5. Candidate path ----------------------------------------------------


def test_candidate_registration_writes_no_price_store(
    client, db, monkeypatch
):
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    freeze_fetch_time(monkeypatch, _at(WED, 16, 0))
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    # The fetched price is not stored, so the response price is the
    # listed price: none without a quotation-imported close (#441).
    assert r.json()["close_price"] is None
    # The resolved dividend and indicators are saved (#577), but
    # the saved row carries no close price.
    rows = db.execute(
        "SELECT close_price, dividend_forecast FROM daily_snapshots"
        " WHERE code = '7777'").fetchall()
    assert len(rows) == 1
    assert rows[0]["close_price"] is None
    assert float(rows[0]["dividend_forecast"]) == 50.0


def test_candidate_registration_not_blocked_by_market_hours(
    client, db, monkeypatch
):
    # The fetch window governs fetch_all only; registering a single
    # candidate during market hours still fetches its quote at once.
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    freeze_fetch_time(monkeypatch, _at(WED, 10, 0))
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    # Dividend/indicators are saved, with no close price (#577/#441).
    rows = db.execute(
        "SELECT close_price FROM daily_snapshots WHERE code = '7777'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["close_price"] is None


def test_stock_resolve_still_saves_nothing(client, db, monkeypatch):
    # 名前が引けるページで解決する（resolve は名前必須）。
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    freeze_fetch_time(monkeypatch, _at(WED, 16, 0))
    r = client.get("/api/v1/stocks/resolve/7777")
    assert r.status_code == 200
    assert r.json() == {"code": "7777", "name": "テスト候補(株)"}
    for table in ("candidates", "daily_snapshots", "stocks"):
        assert db.execute(
            f"SELECT count(*) c FROM {table} WHERE code = '7777'"
        ).fetchone()["c"] == 0
