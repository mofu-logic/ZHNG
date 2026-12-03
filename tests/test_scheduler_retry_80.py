"""Scheduler short-term retry (Issue #80).

Specification (agreed 2026-12-04):
1. Only a scheduler-driven fetch_all("batch") run that raises is
   retried. A run that finishes normally (even with per-code
   failures counted inside it) is not retried.
2. The retry happens exactly once, 30 minutes after the exception.
   If the retry itself raises, there is no further retry (the
   failure is logged).
3. The retry goes through the same fetch_all path, so the usual
   start-time estimate rule (_fetch_refusal) applies to it too.
4. The retry is recorded in fetch_runs: it is fetch_all called
   with note="batch-retry", so fetch_runs.note is "batch-retry"
   (the first attempt keeps note="batch").
5. Manual fetches (note="manual") are out of scope.

The scheduler tests follow the pattern of
tests/test_fetch_start_time.py: a fake db returning the configured
start time, a controllable clock, asyncio.sleep replaced by a fake
that advances that clock, and fetch_all replaced by a fake that
records (note, time) of every call. No test depends on the wall
clock.
"""
import asyncio
from datetime import datetime, timedelta

from app.config import JST
from conftest import freeze_fetch_time
from test_fetch import make_fake_client


# --- scheduler harness ------------------------------------------------

_START = datetime(2026, 11, 27, 0, 59, tzinfo=JST)
_BATCH_AT = datetime(2026, 11, 27, 1, 0, tzinfo=JST)
_RETRY_AT = _BATCH_AT + timedelta(minutes=30)
# Simulated window end: long enough for a (wrong) second retry at
# +60 minutes to fire, well before the next day's regular batch.
_WINDOW_END = datetime(2026, 11, 27, 3, 0, tzinfo=JST)


class _FakeCursor:
    def __init__(self, value):
        self._value = value

    def fetchone(self):
        return {"value": self._value} if self._value is not None else None


class _FakeConn:
    """Minimal connection stand-in: app_config only reads settings."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        key = params[0] if params else None
        return _FakeCursor("01:00" if key == "fetch_start_time" else None)


def _run_scheduler(monkeypatch, outcomes):
    """Run fetch_service.scheduler against fakes until _WINDOW_END.

    outcomes[i] is the result of the i-th fetch_all call: an
    exception instance to raise, or None to succeed. Calls beyond
    the list succeed. Returns the recorded [(note, called_at), ...].
    The fake sleep advances the fake clock by the requested amount;
    once the clock reaches _WINDOW_END the sleep blocks so the
    scheduler parks there instead of running on to the next day.
    """
    from app import fetch_service

    calls = []

    def fake_db():
        return _FakeConn()

    async def fake_fetch_all(note, *, db=None, lock=None):
        calls.append((note, _FakeDateTime.current))
        idx = len(calls) - 1
        outcome = outcomes[idx] if idx < len(outcomes) else None
        if outcome is not None:
            raise outcome

    monkeypatch.setattr(fetch_service, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(fetch_service.logger, "propagate", True)

    class _FakeDateTime(datetime):
        current = _START

        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return cls.current.replace(tzinfo=None)
            return cls.current.astimezone(tz)

    monkeypatch.setattr(fetch_service, "datetime", _FakeDateTime)

    real_sleep = asyncio.sleep
    state = {"blocked": False}

    async def fake_sleep(seconds):
        if _FakeDateTime.current >= _WINDOW_END:
            state["blocked"] = True
            await real_sleep(3600)
            return
        _FakeDateTime.current += timedelta(seconds=seconds)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    async def scenario():
        task = asyncio.create_task(
            fetch_service.scheduler(db=fake_db, lock=asyncio.Lock())
        )
        try:
            for _ in range(600):
                if state["blocked"]:
                    break
                await real_sleep(0.005)
            assert state["blocked"], (
                "scheduler did not settle within the simulated window; "
                f"calls so far: {calls!r}"
            )
            assert not task.done()
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())
    return calls


# --- a. batch raises -> exactly one retry, 30 minutes later -----------


def test_batch_failure_is_retried_once_after_30_minutes(monkeypatch):
    calls = _run_scheduler(
        monkeypatch, [RuntimeError("batch boom"), None]
    )
    assert calls == [
        ("batch", _BATCH_AT),
        ("batch-retry", _RETRY_AT),
    ]


# --- b. retry also raises -> no further retry --------------------------


def test_retry_failure_is_not_retried_again(monkeypatch, caplog):
    with caplog.at_level("ERROR", logger="stock-app"):
        calls = _run_scheduler(
            monkeypatch,
            [RuntimeError("batch boom"), RuntimeError("retry boom")],
        )
    assert calls == [
        ("batch", _BATCH_AT),
        ("batch-retry", _RETRY_AT),
    ]
    # The retry failure must be logged (with a traceback), not
    # silently swallowed.
    assert any(record.exc_info for record in caplog.records)


# --- c. batch succeeds -> no retry --------------------------------------


def test_batch_success_is_not_retried(monkeypatch):
    calls = _run_scheduler(monkeypatch, [None])
    assert calls == [("batch", _BATCH_AT)]


# --- d. real fetch_all("batch-retry") records the note ------------------


def test_fetch_all_batch_retry_records_note_in_fetch_runs(
    db, monkeypatch
):
    """Run the real fetch_all (Yahoo replaced by the fake client of
    tests/test_fetch.py) with note="batch-retry" and check that
    fetch_runs records exactly that note."""
    from app import main

    freeze_fetch_time(monkeypatch)

    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    main._fetch_lock = asyncio.Lock()
    monkeypatch.setattr(
        main.httpx, "AsyncClient", make_fake_client()
    )

    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', '銘柄9999', '東証')"
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', '特定', 800, 100)"
    )
    db.commit()

    asyncio.run(main.fetch_all("batch-retry"))

    runs = db.execute(
        "SELECT * FROM fetch_runs ORDER BY id"
    ).fetchall()
    assert len(runs) == 1
    assert runs[0]["note"] == "batch-retry"
    assert runs[0]["finished_at"] is not None
    assert runs[0]["ok_count"] == 1
    assert runs[0]["ng_count"] == 0
