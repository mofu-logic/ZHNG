"""Fetch-in-progress guard for fetch_start_time (Issue #236).

Specification (agreed 2026-12-04):
- "データ取得中" covers a fetch actually running (batch or manual)
  and the wait for a scheduled scheduler retry.
- While fetching, the settings page disables the fetch_start_time
  input and shows that data is being fetched and the start time
  cannot be changed.
- The server also refuses: a PUT /api/v1/settings whose
  fetch_start_time differs from the stored value while fetching is
  rejected with 409 and nothing is updated. The same value passes
  (other settings may still be saved), because the settings form
  always sends every field.
- The shared state lives in app.fetch_service: fetch_all and the
  scheduler update it, readers use fetch_in_progress(). The submit
  script must still send the current value even though a disabled
  input is absent from FormData.

No test depends on the wall clock: scheduler tests reuse the fake
clock pattern of tests/test_scheduler_retry_80.py, and the real
fetch_all test uses freeze_fetch_time.
"""
import asyncio
import re
from datetime import datetime, timedelta

import pytest

from app import fetch_service
from app.config import JST
from conftest import freeze_fetch_time
from test_api import KPI_PAYLOAD
from test_fetch import make_fake_client


@pytest.fixture(autouse=True)
def _reset_fetch_state():
    fetch_service._set_fetch_running(False)
    fetch_service._set_retry_scheduled(None)
    yield
    fetch_service._set_fetch_running(False)
    fetch_service._set_retry_scheduled(None)


def _put(client, **overrides):
    return client.put(
        "/api/v1/settings", json={**KPI_PAYLOAD, **overrides}
    )


def _fetch_start_time_input(html):
    for tag in re.findall(r"<input\b[^>]*>", html):
        if 'name="fetch_start_time"' in tag:
            return tag
    return None


# --- 1. shared state in fetch_service ---------------------------------


def test_fetch_in_progress_defaults_to_false():
    assert fetch_service.fetch_in_progress() is False


def test_fetch_in_progress_while_running():
    fetch_service._set_fetch_running(True)
    assert fetch_service.fetch_in_progress() is True
    fetch_service._set_fetch_running(False)
    assert fetch_service.fetch_in_progress() is False


def test_fetch_in_progress_while_retry_scheduled():
    at = datetime(2026, 11, 27, 1, 30, tzinfo=JST)
    fetch_service._set_retry_scheduled(at)
    assert fetch_service.fetch_in_progress() is True
    fetch_service._set_retry_scheduled(None)
    assert fetch_service.fetch_in_progress() is False


# --- 2. fetch_all updates the running state ----------------------------


def test_fetch_all_marks_running_during_and_clears_after(
    db, monkeypatch
):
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

    seen = []
    real_store = fetch_service._fetch_and_store_one

    async def spying_store(*a, **k):
        seen.append(fetch_service.fetch_in_progress())
        return await real_store(*a, **k)

    monkeypatch.setattr(
        fetch_service, "_fetch_and_store_one", spying_store
    )

    asyncio.run(main.fetch_all("manual"))

    assert seen == [True]
    assert fetch_service.fetch_in_progress() is False


# --- 3. scheduler retry wait counts as fetching -------------------------

_START = datetime(2026, 11, 27, 0, 59, tzinfo=JST)
_BATCH_AT = datetime(2026, 11, 27, 1, 0, tzinfo=JST)
_RETRY_AT = _BATCH_AT + timedelta(minutes=30)
_WINDOW_END = datetime(2026, 11, 27, 3, 0, tzinfo=JST)


class _FakeCursor:
    def __init__(self, value):
        self._value = value

    def fetchone(self):
        return {"value": self._value} if self._value is not None else None


class _FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        key = params[0] if params else None
        return _FakeCursor("01:00" if key == "fetch_start_time" else None)


def test_scheduler_retry_wait_is_fetch_in_progress(monkeypatch):
    """After a batch failure, fetch_in_progress() stays True during
    the 30-minute retry wait and clears once the retry has run."""
    calls = []
    states_during_wait = []

    def fake_db():
        return _FakeConn()

    async def fake_fetch_all(note, *, db=None, lock=None):
        calls.append(note)
        if note == "batch":
            raise RuntimeError("batch boom")

    monkeypatch.setattr(fetch_service, "fetch_all", fake_fetch_all)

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
        if _BATCH_AT < _FakeDateTime.current < _RETRY_AT:
            states_during_wait.append(
                fetch_service.fetch_in_progress()
            )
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
            assert state["blocked"]
            assert not task.done()
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())

    assert calls == ["batch", "batch-retry"]
    assert states_during_wait, "retry wait was never observed"
    assert all(states_during_wait)
    assert fetch_service.fetch_in_progress() is False


# --- 4. server-side refusal (PUT /api/v1/settings) ----------------------


def test_settings_put_rejects_start_time_change_while_running(
    client, db
):
    fetch_service._set_fetch_running(True)
    r = _put(client, fetch_start_time="02:00", tax_rate_pct=10.0)
    assert r.status_code == 409
    got = client.get("/api/v1/settings").json()
    # The whole update is rejected: neither the start time nor the
    # other fields change.
    assert got["fetch_start_time"] == "01:00"
    assert got["tax_rate_pct"] == pytest.approx(20.315)


def test_settings_put_rejects_start_time_change_while_retry_scheduled(
    client, db
):
    fetch_service._set_retry_scheduled(
        datetime(2026, 11, 27, 1, 30, tzinfo=JST)
    )
    r = _put(client, fetch_start_time="02:00")
    assert r.status_code == 409
    got = client.get("/api/v1/settings").json()
    assert got["fetch_start_time"] == "01:00"


def test_settings_put_same_start_time_passes_while_running(client, db):
    fetch_service._set_fetch_running(True)
    r = _put(client, fetch_start_time="01:00", tax_rate_pct=10.0)
    assert r.status_code == 200
    got = client.get("/api/v1/settings").json()
    assert got["fetch_start_time"] == "01:00"
    assert got["tax_rate_pct"] == pytest.approx(10.0)


def test_settings_put_start_time_change_passes_when_idle(client, db):
    r = _put(client, fetch_start_time="02:00")
    assert r.status_code == 200
    assert r.json()["fetch_start_time"] == "02:00"


# --- 5. settings page ----------------------------------------------------


def test_settings_page_disables_start_time_while_running(client, db):
    fetch_service._set_fetch_running(True)
    page = client.get("/settings").text
    assert "データ取得中" in page
    assert "開始時刻" in page and "変更できません" in page
    tag = _fetch_start_time_input(page)
    assert tag is not None
    assert "disabled" in tag


def test_settings_page_disables_start_time_while_retry_scheduled(
    client, db
):
    fetch_service._set_retry_scheduled(
        datetime(2026, 11, 27, 1, 30, tzinfo=JST)
    )
    page = client.get("/settings").text
    assert "データ取得中" in page
    tag = _fetch_start_time_input(page)
    assert tag is not None
    assert "disabled" in tag


def test_settings_page_enables_start_time_when_idle(client, db):
    page = client.get("/settings").text
    assert "データ取得中" not in page
    tag = _fetch_start_time_input(page)
    assert tag is not None
    assert "disabled" not in tag


def test_settings_submit_script_reads_disabled_input_value(client, db):
    """A disabled input is absent from FormData, so the submit script
    must read the current value from the input element itself;
    otherwise fetch_start_time would be sent as null while fetching
    and the save would break."""
    fetch_service._set_fetch_running(True)
    page = client.get("/settings").text
    assert '[name="fetch_start_time"]' in page
