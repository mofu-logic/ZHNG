"""夜間バッチ開始時刻設定（fetch_start_time）の廃止（Issue #637）。

仕様（2026-12-22決定）:
- 設定画面「データ取得」節と fetch_start_time 設定を廃止し、夜間
  バッチは01:00 JST固定にする。
- 設定APIの入出力に fetch_start_time は含めない。保存行は
  マイグレーションで削除する。
- 保有株一覧・データ更新画面の注記は固定時刻01:00を表示し、
  スケジューラと同じ定数を引く（古い保存行が残っていても
  表示・実行時刻は変わらない）。
- スケジューラは設定をDBから読み直さない。
"""
import asyncio
from datetime import datetime

import pytest

from app.config import JST
from conftest import run_alembic, scratch_db_url, seed_settings
from test_api import KPI_PAYLOAD


# --- 設定API --------------------------------------------------------


def test_settings_api_has_no_fetch_start_time(client, db):
    settings = client.get("/api/v1/settings").json()
    assert "fetch_start_time" not in settings

    r = client.put("/api/v1/settings", json=KPI_PAYLOAD)
    assert r.status_code == 200
    assert "fetch_start_time" not in r.json()
    # 保存行も作られない。
    row = db.execute(
        "SELECT value FROM settings WHERE key = 'fetch_start_time'"
    ).fetchone()
    assert row is None


def test_settings_api_ignores_legacy_fetch_start_time(client, db):
    """旧クライアントが送ってきた fetch_start_time は無視され、
    他の設定保存は通常どおり通る（開始時刻は変わらない）。"""
    r = client.put(
        "/api/v1/settings",
        json={**KPI_PAYLOAD, "fetch_start_time": "02:30"},
    )
    assert r.status_code == 200
    assert "fetch_start_time" not in r.json()
    row = db.execute(
        "SELECT value FROM settings WHERE key = 'fetch_start_time'"
    ).fetchone()
    assert row is None


# --- 設定画面 --------------------------------------------------------


def test_settings_page_has_no_data_fetch_section(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    assert "<h2>データ取得</h2>" not in page
    assert "fetch_start_time" not in page
    assert "夜間バッチの開始時刻" not in page
    assert "KPI・優待の設定です" in page


# --- 注記は固定時刻01:00（古い保存行に引きずられない） --------------


def _seed_stale_start_time(db):
    seed_settings(db)
    db.execute(
        "INSERT INTO settings(key, value)"
        " VALUES ('fetch_start_time', '02:30')"
        " ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value"
    )
    db.commit()


def test_dashboard_shows_fixed_batch_time(client, db):
    _seed_stale_start_time(db)
    page = client.get("/").text
    assert "株式相場表の終値／配当予想の反映は夜間バッチ 01:00 JST" in page
    assert "夜間バッチ 02:30 JST" not in page


def test_data_page_shows_fixed_batch_time(client, db):
    _seed_stale_start_time(db)
    page = client.get("/data").text
    assert (
        "配当予想・銘柄名・市場・業種のJ-Quants反映は、"
        "夜間バッチで毎日 01:00 JST に自動実行されます。"
    ) in page
    assert "毎日 02:30 JST" not in page


# --- スケジューラは01:00固定で、設定を読み直さない ------------------


@pytest.mark.parametrize(
    "now,expected",
    [
        (datetime(2026, 11, 27, 0, 30, tzinfo=JST),
         datetime(2026, 11, 27, 1, 0, tzinfo=JST)),
        (datetime(2026, 11, 27, 1, 0, tzinfo=JST),
         datetime(2026, 11, 28, 1, 0, tzinfo=JST)),
        (datetime(2026, 11, 27, 23, 59, tzinfo=JST),
         datetime(2026, 11, 28, 1, 0, tzinfo=JST)),
    ],
)
def test_next_run_at_fixed_0100(now, expected):
    from app.fetch_scheduler import NIGHTLY_BATCH_START_TIME, next_run_at

    assert NIGHTLY_BATCH_START_TIME == "01:00"
    assert next_run_at(now, NIGHTLY_BATCH_START_TIME) == expected


def test_scheduler_fires_at_fixed_0100_without_reading_settings(
    monkeypatch,
):
    from app import fetch_service

    def fake_db():
        raise AssertionError("scheduler must not read settings from DB")

    fetched = []

    async def fake_fetch_all(note, *, db=None, lock=None):
        fetched.append(note)

    monkeypatch.setattr(fetch_service, "fetch_all", fake_fetch_all)

    times = [
        datetime(2026, 11, 27, 0, 59, 59, tzinfo=JST),
        datetime(2026, 11, 27, 1, 0, 1, tzinfo=JST),
    ]

    class FakeDateTime(datetime):
        _idx = 0

        @classmethod
        def now(cls, tz=None):
            idx = min(cls._idx, len(times) - 1)
            cls._idx += 1
            return times[idx]

    monkeypatch.setattr(fetch_service, "datetime", FakeDateTime)

    real_sleep = asyncio.sleep

    async def instant_sleep(*a, **k):
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", instant_sleep)

    async def scenario():
        task = asyncio.create_task(
            fetch_service.scheduler(db=fake_db, lock=asyncio.Lock())
        )
        try:
            for _ in range(200):
                if fetched:
                    break
                await real_sleep(0.005)
            assert not task.done()
            assert fetched == ["batch"]
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())


# --- マイグレーションで保存行を削除する ------------------------------


def test_migration_removes_fetch_start_time_row(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", "head")
    scratch_db.execute(
        "INSERT INTO settings(key, value) VALUES"
        " ('fetch_start_time', '02:30'), ('tax_rate', '0.20315')"
        " ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value"
    )
    scratch_db.commit()
    # 0042 時点へ戻して head を当て直すと、廃止キーの行だけ消える。
    run_alembic(url, "stamp", "0042_benefit_arrival_dates")
    run_alembic(url, "upgrade", "head")
    rows = dict(
        scratch_db.execute(
            "SELECT key, value FROM settings"
            " WHERE key IN ('fetch_start_time', 'tax_rate')"
        ).fetchall()
    )
    assert "fetch_start_time" not in rows
    assert rows["tax_rate"] == "0.20315"
