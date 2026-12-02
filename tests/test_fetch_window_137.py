"""Issue #137: trading calendar, fetch window, and snapshot dating.

Behavioural specification, written before the implementation:

1. A trading-day calendar: exchange holidays are weekends, national
   holidays (from the Cabinet Office CSV, stored in the DB and
   refreshed at the nightly batch about once a year) and Dec 31-Jan 3.
   While stored holidays exist they decide; with no stored data at
   all, weekends alone decide. A failed yearly holiday refresh is
   announced on the summary page until a refresh succeeds.
2. fetch_all (batch and manual alike) does not start on a trading day
   between 09:00 and 15:30, and does not start when the estimated
   duration (45 seconds per code) plus a one-hour buffer would finish
   after the next trading day's 09:00.
3. A refused fetch still leaves a fetch_runs row with total_count 0
   and the reason in its note, plus an app_logs record. The summary
   page shows the reason with a remedy that depends on the reason
   (overrun -> change the fetch start time in the settings; market
   open -> a manual fetch is possible after the close). A refused
   manual fetch is also explained on the /data page right away.
4. daily_snapshots.snap_date is the trading day the price belongs to:
   a fetch on a trading day at/after 15:30 is that day; anything else
   (late night, early morning, a non-trading day) is the previous
   trading day. The Nikkei snapshot follows the same rule.
5. Candidate registration fetches a quote immediately but must not
   write daily_snapshots (price_points are still recorded); the
   candidate preview still saves nothing.

Time is frozen by replacing the ``datetime`` class of the two modules
that own the existing entry points (app.fetch_service for fetch_all,
app.main for the candidate API), the same pattern as
tests/test_fetch_start_time.py. The holiday CSV is served (or failed)
by the fake httpx client, like the Yahoo pages in test_fetch.py.

NOTE on ordering: the holiday-failure test must run before any test
that successfully loads the holiday CSV in this file, because the
stored holidays are not part of conftest's truncated TABLES.
"""
import asyncio
from datetime import date, datetime

import pytest

from app import fetch_service, main
from app.config import JST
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

# Loose wording pins: the spec fixes the *content* of the reason and
# the remedy, not their exact phrasing, so a test accepts any of the
# natural wordings for each.
MARKET_OPEN_WORDS = ("市場", "取引時間", "場が開", "開いている", "9:00", "15:30")
OVERRUN_WORDS = ("完了見込み", "見込み", "翌取引日", "間に合", "所要", "見積")


def _contains_any(text, words):
    return any(w in text for w in words)


def _at(d, hour, minute=0):
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=JST)


def _freeze_time(monkeypatch, moment):
    """Pin datetime.now() in fetch_service and main to ``moment``."""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return moment.replace(tzinfo=None)
            return moment.astimezone(tz)

    monkeypatch.setattr(fetch_service, "datetime", FrozenDateTime)
    monkeypatch.setattr(main, "datetime", FrozenDateTime)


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
        monkeypatch.setattr(main.httpx, "AsyncClient", cls)

    return install


def _only_run(db):
    runs = db.execute("SELECT * FROM fetch_runs ORDER BY id").fetchall()
    assert len(runs) == 1
    return runs[0]


def _assert_refused(db, words):
    """The refusal contract of spec item 3, minus the page displays."""
    run = _only_run(db)
    assert run["finished_at"] is not None
    assert run["total_count"] == 0
    assert (run["ok_count"] or 0) == 0
    assert (run["ng_count"] or 0) == 0
    assert _contains_any(run["note"] or "", words), run["note"]
    # Nothing was fetched.
    assert db.execute(
        "SELECT count(*) c FROM price_points"
    ).fetchone()["c"] == 0
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots"
    ).fetchone()["c"] == 0
    # The refusal is also recorded in app_logs with its reason.
    logs = db.execute("SELECT body, attributes FROM app_logs").fetchall()
    assert any(
        _contains_any(
            (row["body"] or "") + str(row["attributes"] or ""), words
        )
        for row in logs
    ), "no app_logs row carries the refusal reason"


def _seed_many_stocks(db, count):
    """Bulk-seed ``count`` held stocks (codes 2001, 2002, ...)."""
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " SELECT (2000 + g)::text, '銘柄' || g, '東証'"
        " FROM generate_series(1, %s) g",
        (count,),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " SELECT (2000 + g)::text, '特定', 800, 100"
        " FROM generate_series(1, %s) g",
        (count,),
    )
    db.commit()


# --- 2/3. Market-hours window ---------------------------------------


@pytest.mark.parametrize("hour,minute", [(9, 0), (12, 0), (15, 29)])
def test_fetch_all_refused_during_market_hours(
    db, fake_fetch, monkeypatch, hour, minute
):
    _seed_two_stocks(db)
    fake_fetch()
    _freeze_time(monkeypatch, _at(WED, hour, minute))
    asyncio.run(main.fetch_all("batch"))
    _assert_refused(db, MARKET_OPEN_WORDS)


def test_fetch_all_refused_for_manual_during_market_hours(
    db, fake_fetch, monkeypatch
):
    # The window applies to the manual fetch exactly as to the batch.
    _seed_two_stocks(db)
    fake_fetch()
    _freeze_time(monkeypatch, _at(WED, 10, 0))
    asyncio.run(main.fetch_all("manual"))
    _assert_refused(db, MARKET_OPEN_WORDS)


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
    _freeze_time(monkeypatch, moment)
    asyncio.run(main.fetch_all("batch"))
    run = _only_run(db)
    assert run["total_count"] == 2
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0


# --- 2/3. Estimated-overrun window ------------------------------------
# Thursday 2026-11-26 02:00 JST: the next trading day is that same
# Thursday, whose 09:00 is 7 hours away. With the 1-hour buffer, the
# estimate must fit in 6 hours: 480 codes x 45s = exactly 6h (starts),
# 481 codes = 6h00m45s (refused).


def test_fetch_all_refused_when_estimate_overruns_next_open(
    db, fake_fetch, monkeypatch
):
    _seed_many_stocks(db, 481)
    fake_fetch()
    _freeze_time(monkeypatch, _at(date(2026, 11, 26), 2, 0))
    asyncio.run(main.fetch_all("batch"))
    _assert_refused(db, OVERRUN_WORDS)


def test_fetch_all_refused_when_estimate_overruns_same_day_open(
    db, fake_fetch, monkeypatch
):
    # Wednesday 08:59, just before the open: the deadline is the
    # first trading day's 09:00 after the start, i.e. that same
    # morning's 09:00. Two codes x 45s plus the 1-hour buffer would
    # finish after 09:00, so the fetch is refused as an overrun.
    _seed_two_stocks(db)
    fake_fetch()
    _freeze_time(monkeypatch, _at(WED, 8, 59))
    asyncio.run(main.fetch_all("batch"))
    _assert_refused(db, OVERRUN_WORDS)


def test_fetch_all_starts_when_estimate_exactly_fits(
    db, fake_fetch, monkeypatch
):
    # "Exceeds" refuses; finishing exactly at the deadline starts.
    _seed_many_stocks(db, 480)
    fake_fetch()
    _freeze_time(monkeypatch, _at(date(2026, 11, 26), 2, 0))
    asyncio.run(main.fetch_all("batch"))
    run = _only_run(db)
    assert run["total_count"] == 480
    assert run["ok_count"] == 480
    assert run["ng_count"] == 0


def _refused_note(db):
    run = _only_run(db)
    assert run["total_count"] == 0
    return run["note"] or ""


@pytest.mark.parametrize(
    "moment,count,deadline_day",
    [
        # Nightly batch at 01:00 on a trading day: the deadline is
        # that same day's 09:00, not the next trading day's.
        (_at(WED, 1, 0), 600, "2026年11月25日"),
        # Just before the open (08:59): same-day 09:00 deadline.
        (_at(WED, 8, 59), 2, "2026年11月25日"),
        # After the close: the deadline is the next trading day's
        # 09:00 (Thursday 2026-11-26), and the reason must say so.
        (_at(WED, 16, 0), 2000, "2026年11月26日"),
    ],
)
def test_overrun_reason_names_the_actual_deadline(
    db, fake_fetch, monkeypatch, moment, count, deadline_day
):
    # Regression (review of #137): the overrun reason used to claim
    # "the next trading day's 09:00" in every case, which is false
    # when the deadline is the same day's 09:00 (the standard 01:00
    # nightly batch, or a start just before the open). The reason
    # recorded in fetch_runs must name the actual deadline date.
    _seed_many_stocks(db, count)
    fake_fetch()
    _freeze_time(monkeypatch, moment)
    asyncio.run(main.fetch_all("batch"))
    note = _refused_note(db)
    assert "完了見込み" in note
    assert deadline_day in note, note
    assert "9:00" in note
    if deadline_day == "2026年11月25日":
        assert "翌取引日" not in note, note


def test_summary_shows_overrun_deadline_and_remedy_for_same_day(
    client, db, fake_fetch, monkeypatch
):
    # The dynamic reason must still reach the summary page together
    # with the remedy keyed to the overrun reason.
    _seed_many_stocks(db, 600)
    fake_fetch()
    _freeze_time(monkeypatch, _at(WED, 1, 0))
    asyncio.run(main.fetch_all("batch"))
    page = client.get("/summary").text
    assert "2026年11月25日" in page
    assert "翌取引日" not in page
    assert "設定" in page
    assert "開始時刻" in page


def test_data_page_shows_overrun_reason_with_actual_deadline(
    client, db, fake_fetch, monkeypatch
):
    _seed_many_stocks(db, 600)
    fake_fetch()
    _freeze_time(monkeypatch, _at(WED, 1, 0))
    asyncio.run(main.fetch_all("batch"))
    page = client.get("/data").text
    assert "2026年11月25日" in page
    assert "翌取引日" not in page


# --- 3. Refusal displays ------------------------------------------------


def test_summary_shows_market_open_refusal_with_remedy(
    client, db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    fake_fetch()
    _freeze_time(monkeypatch, _at(WED, 10, 0))
    asyncio.run(main.fetch_all("batch"))
    page = client.get("/summary").text
    # Reason and remedy: after the market closes, a manual fetch works.
    assert _contains_any(page, MARKET_OPEN_WORDS)
    assert "手動" in page
    assert _contains_any(page, ("閉まった", "閉場", "15:30", "終了後"))


def test_summary_shows_overrun_refusal_with_remedy(
    client, db, fake_fetch, monkeypatch
):
    _seed_many_stocks(db, 481)
    fake_fetch()
    _freeze_time(monkeypatch, _at(date(2026, 11, 26), 2, 0))
    asyncio.run(main.fetch_all("batch"))
    page = client.get("/summary").text
    # Reason and remedy: change the fetch start time in the settings.
    assert _contains_any(page, OVERRUN_WORDS)
    assert "設定" in page
    assert "開始時刻" in page


def test_data_page_explains_refused_manual_fetch(
    client, db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    fake_fetch()
    _freeze_time(monkeypatch, _at(WED, 10, 0))
    r = client.post("/fetch", follow_redirects=False)
    assert r.status_code == 303
    # The refusal was recorded as a total-0 run...
    run = _only_run(db)
    assert run["total_count"] == 0
    # ...and the /data page the user lands on explains it on the spot.
    page = client.get("/data").text
    assert _contains_any(page, MARKET_OPEN_WORDS)


# --- 1. Holiday CSV failure (before any successful load, see header) ---


def test_holiday_fetch_failure_announced_on_summary_until_success(
    client, db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    failing_client, requests = make_holiday_client(mode="fail")
    fake_fetch(client_class=failing_client)
    _freeze_time(monkeypatch, _at(WED, 1, 0))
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
    _freeze_time(monkeypatch, _at(date(2026, 11, 26), 1, 0))
    asyncio.run(main.fetch_all("batch"))
    page = client.get("/summary").text
    assert "祝日" not in page


def test_batch_uses_weekends_only_when_holiday_csv_unavailable(
    db, fake_fetch, monkeypatch
):
    # No holiday data has ever been stored and the CSV is down: the
    # judgement falls back to weekends only, so a Monday that happens
    # to be a national holiday still counts as a trading day and the
    # market-hours window refuses the fetch.
    _seed_two_stocks(db)
    failing_client, _ = make_holiday_client(mode="fail")
    fake_fetch(client_class=failing_client)
    _freeze_time(monkeypatch, _at(HOLIDAY_MON, 10, 0))
    asyncio.run(main.fetch_all("batch"))
    _assert_refused(db, MARKET_OPEN_WORDS)


# --- 1. Holiday CSV: fetch at the batch, reuse, stored data -------------


def test_holiday_csv_fetched_at_batch_and_not_refetched_while_fresh(
    db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    ok_client, requests = make_holiday_client(mode="ok")
    fake_fetch(client_class=ok_client)
    _freeze_time(monkeypatch, _at(PREV_FRIDAY, 1, 0))
    asyncio.run(main.fetch_all("batch"))
    assert len(requests) >= 1, "the batch never fetched the holiday CSV"
    fetched = len(requests)
    # The next night's batch reuses the stored holidays (the refresh
    # is yearly, not nightly).
    _freeze_time(monkeypatch, _at(date(2026, 11, 21), 1, 0))
    asyncio.run(main.fetch_all("batch"))
    assert len(requests) == fetched


def test_stored_holidays_make_holiday_a_non_trading_day(
    db, fake_fetch, monkeypatch
):
    _seed_two_stocks(db)
    ok_client, _ = make_holiday_client(mode="ok")
    fake_fetch(client_class=ok_client)
    # Load the holidays via Friday night's batch.
    _freeze_time(monkeypatch, _at(PREV_FRIDAY, 1, 0))
    asyncio.run(main.fetch_all("batch"))
    db.execute("DELETE FROM fetch_runs")
    db.execute("DELETE FROM daily_snapshots")
    db.execute("DELETE FROM price_points")
    db.commit()
    # Monday 2026-11-23 10:00 would be inside market hours if it were
    # a trading day; as a stored holiday the fetch starts, and its
    # snapshots belong to the previous trading day (Friday).
    _freeze_time(monkeypatch, _at(HOLIDAY_MON, 10, 0))
    asyncio.run(main.fetch_all("batch"))
    run = _only_run(db)
    assert run["ok_count"] == 2
    dates = {
        r["snap_date"]
        for r in db.execute("SELECT snap_date FROM daily_snapshots").fetchall()
    }
    assert dates == {PREV_FRIDAY}


# --- 4. Snapshot date attribution ---------------------------------------


@pytest.mark.parametrize(
    "moment,expected",
    [
        # Trading day after the close: that trading day. (Guard: the
        # old JST-9h rule agreed here.)
        (_at(WED, 16, 0), WED),
        (_at(WED, 15, 30), WED),
        # Trading day in the small hours (the nightly batch): the
        # previous trading day. (Guard: the old rule agreed here too.)
        (_at(WED, 1, 0), date(2026, 11, 24)),
        # Saturday afternoon: Friday.
        (_at(date(2026, 11, 28), 16, 0), date(2026, 11, 27)),
        # Sunday in the small hours: Friday, not Saturday.
        (_at(date(2026, 11, 29), 1, 0), date(2026, 11, 27)),
        # Monday in the small hours: Friday, not Sunday.
        (_at(date(2026, 11, 30), 1, 0), date(2026, 11, 27)),
        # Year-end closure: Dec 31 belongs to Dec 30.
        (_at(date(2026, 12, 31), 16, 0), date(2026, 12, 30)),
        # The first batch of the new year (Jan 4, small hours) still
        # belongs to the last trading day of the old year, Dec 30:
        # Dec 31-Jan 3 are all exchange holidays.
        (_at(date(2027, 1, 4), 1, 0), date(2026, 12, 30)),
    ],
)
def test_snapshot_date_is_the_trading_day_the_price_belongs_to(
    db, fake_fetch, monkeypatch, moment, expected
):
    _seed_two_stocks(db)
    fake_fetch()
    _freeze_time(monkeypatch, moment)
    asyncio.run(main.fetch_all("batch"))
    rows = db.execute(
        "SELECT code, snap_date FROM daily_snapshots ORDER BY code"
    ).fetchall()
    # Stocks and the Nikkei alike carry exactly the expected date.
    assert [r["code"] for r in rows] == ["8888", "9999", "N225"]
    assert {r["snap_date"] for r in rows} == {expected}


# --- 5. Candidate path ----------------------------------------------------


def test_candidate_registration_writes_no_snapshot(
    client, db, monkeypatch
):
    monkeypatch.setattr(main.httpx, "AsyncClient", make_fake_client())
    _freeze_time(monkeypatch, _at(WED, 16, 0))
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    assert r.json()["close_price"] == 1000.0
    # The immediate quote is kept as a price point (as today)...
    assert db.execute(
        "SELECT count(*) c FROM price_points WHERE code = '7777'"
    ).fetchone()["c"] == 1
    # ...but no daily snapshot is written for a candidate registration.
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code = '7777'"
    ).fetchone()["c"] == 0


def test_candidate_registration_not_blocked_by_market_hours(
    client, db, monkeypatch
):
    # The fetch window governs fetch_all only; registering a single
    # candidate during market hours still fetches its quote at once.
    monkeypatch.setattr(main.httpx, "AsyncClient", make_fake_client())
    _freeze_time(monkeypatch, _at(WED, 10, 0))
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    assert db.execute(
        "SELECT count(*) c FROM price_points WHERE code = '7777'"
    ).fetchone()["c"] == 1
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots WHERE code = '7777'"
    ).fetchone()["c"] == 0


def test_candidate_preview_still_saves_nothing(client, db, monkeypatch):
    monkeypatch.setattr(main.httpx, "AsyncClient", make_fake_client())
    _freeze_time(monkeypatch, _at(WED, 16, 0))
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    assert r.json()["close_price"] == 1000.0
    for table in ("candidates", "price_points", "daily_snapshots"):
        assert db.execute(
            f"SELECT count(*) c FROM {table} WHERE code = '7777'"
        ).fetchone()["c"] == 0
