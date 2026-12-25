"""J-Quants財務サマリーの取得と蓄積（差分・初回埋め・常駐ループ）。

解析コンテナ（analysis-index）の常駐ループに相乗りし、EDINET側
とは別タスクで動く（Issue #487）。取得の失敗でEDINET日次差分・
抽出ジョブ・常駐ループを落とさないよう、失敗・スキップは例外に
せず理由付きの summary で返し、ログにも記録する。ログ・例外・
reason にAPIキー、数値の内容、DB接続URL／パスワードを含めない。

進捗は解析用DBの jquants_fetch_progress（単一行）に保存する。
- latest_fetched_date: 取得済みの最新の開示日（差分の起点）
- backfill_next_date: 初回埋めで次に取る開示日（新しい日から
  さかのぼるため、最新予想が先に使えるようになる）
- backfill_from_date: 初回埋めの最古日（開始時点の境界の2年前）

1回の実行では、まず差分（前回取得日を含めて12週間遅延の境界
まで）を進め、残りの予算で初回埋めをさかのぼる。日ごとに
コミットするため、途中停止しても続きから再開できる。
"""

import asyncio
import os
from contextlib import suppress
from datetime import datetime, timedelta
from functools import partial

import httpx
import psycopg
from psycopg.rows import dict_row

from app.edinet_index_serve import next_daily_sync_at
from app.jquants_fins import (
    DEFAULT_INTERVAL_SECONDS,
    FINS_SUMMARY_URL,
    available_to,
    backfill_from,
    ensure_jquants_schema,
    parse_fins_payload,
    store_rows,
)
from app.observability import emit_event
from app.timezones import JST
from app.tuning import TUNING

# 初期構築・差分の排他に使うアドバイザリロックのキー。
ADVISORY_LOCK_KEY = 487001
# 1回の実行で取る日数の上限。初回埋め（約730日）を数回に分け、
# 失敗時の再試行と進捗ログの粒度を保つ。
DEFAULT_MAX_DAYS = 120
# 常駐ループの待ち時間。初回埋めの途中は短く、失敗時は長く空け、
# 完了後は翌01:00 JST（EDINET日次差分と同じ時刻）に差分を取る。
# 値は tuning.toml が正（Issue #740）。
BACKFILL_POLL_SECONDS = TUNING.jquants.backfill_poll_seconds
FAILURE_RETRY_SECONDS = TUNING.jquants.failure_retry_seconds
SKIPPED_RETRY_SECONDS = TUNING.jquants.skipped_retry_seconds


class _FetchFailure(Exception):
    """1日分の取得失敗。reason はキー等を含まない形に整えて持つ。"""


def _summary(status, fetched_days=0, stored_rows=0,
             backfill_remaining_days=None, latest_fetched_date=None,
             backfill_next_date=None, reason=None):
    return {
        "status": status,
        "fetched_days": fetched_days,
        "stored_rows": stored_rows,
        "backfill_remaining_days": backfill_remaining_days,
        "latest_fetched_date": latest_fetched_date,
        "backfill_next_date": backfill_next_date,
        "reason": reason,
    }


def _skipped(reason):
    emit_event("jquants_fins.skipped", severity="WARNING", reason=reason)
    return _summary("skipped", reason=reason)


def _failed(reason, **kwargs):
    emit_event("jquants_fins.failed", severity="ERROR", reason=reason)
    return _summary("failed", reason=reason, **kwargs)


def _db_failed(exc, **kwargs):
    """解析用DBの失敗を、例外文字列を出さずに記録する。

    接続失敗の例外文字列には接続URL・パスワードが含まれ得るため、
    理由には例外の型名だけを含める。
    """
    return _failed(
        "解析用DBへ接続できないか、蓄積に失敗しました"
        f"（{type(exc).__name__}）。"
        "解析用DBの作成と接続設定を確認してください", **kwargs)


async def _fetch_day(client, day, api_key, pace):
    """1開示日分を全銘柄取得する。pagination_key があれば辿る。"""
    rows = []
    params = {"date": day.isoformat()}
    while True:
        await pace()
        try:
            response = await client.get(
                FINS_SUMMARY_URL, params=params,
                headers={"x-api-key": api_key})
        except httpx.HTTPError as e:
            raise _FetchFailure(
                f"J-Quants APIへの接続に失敗しました（{type(e).__name__}）")
        if response.status_code != 200:
            raise _FetchFailure(
                f"J-Quants APIがHTTP {response.status_code}を返しました")
        try:
            payload = response.json()
        except ValueError:
            raise _FetchFailure("J-Quants APIの応答がJSONではありません")
        try:
            rows.extend(parse_fins_payload(payload))
        except ValueError as e:
            raise _FetchFailure(str(e).replace(api_key, "***"))
        pagination_key = payload.get("pagination_key")
        if not pagination_key:
            return rows
        params = {"date": day.isoformat(),
                  "pagination_key": pagination_key}


def _read_progress(conn):
    return conn.execute(
        "SELECT latest_fetched_date, backfill_next_date,"
        " backfill_from_date FROM jquants_fetch_progress"
        " WHERE id = 1").fetchone()


def _write_progress(conn, latest, backfill_next, backfill_from_date):
    conn.execute(
        "INSERT INTO jquants_fetch_progress"
        "(id, latest_fetched_date, backfill_next_date,"
        " backfill_from_date, updated_at)"
        " VALUES (1, %s, %s, %s, now())"
        " ON CONFLICT(id) DO UPDATE SET"
        " latest_fetched_date = EXCLUDED.latest_fetched_date,"
        " backfill_next_date = EXCLUDED.backfill_next_date,"
        " backfill_from_date = EXCLUDED.backfill_from_date,"
        " updated_at = now()",
        (latest, backfill_next, backfill_from_date))


def _remaining(backfill_next, backfill_from_date):
    if backfill_next is None or backfill_next < backfill_from_date:
        return 0
    return (backfill_next - backfill_from_date).days + 1


async def _sync_locked(conn, key, today, interval_seconds, sleep_fn,
                       max_days):
    boundary = available_to(today)
    progress = _read_progress(conn)
    if progress is None:
        latest = None
        backfill_next = boundary
        oldest = backfill_from(boundary)
    else:
        latest = progress["latest_fetched_date"]
        backfill_next = progress["backfill_next_date"]
        oldest = progress["backfill_from_date"]
    emit_event("jquants_fins.started",
               available_to=boundary.isoformat(),
               backfill_remaining_days=_remaining(backfill_next, oldest))

    requests = 0

    async def pace():
        # リクエスト間だけ空け、最初の前と最後の後には空けない。
        nonlocal requests
        if requests:
            await sleep_fn(interval_seconds)
        requests += 1

    fetched_days = 0
    stored_rows = 0

    async def fetch_and_store(day):
        nonlocal fetched_days, stored_rows
        rows = await _fetch_day(client, day, key, pace)
        store_rows(conn, rows)
        fetched_days += 1
        stored_rows += len(rows)

    try:
        async with httpx.AsyncClient(
                timeout=TUNING.jquants.summary_timeout_seconds) as client:
            # 差分: 前回取得日を含めて境界まで（再取得は冪等）。
            # 初回は境界の日を先に取り、最新予想を使えるようにする。
            # 境界まで取得済みなら差分はない（境界の開示は12週間
            # 前のもので確定しており、再取得は不要）。
            if latest is None:
                day = boundary
            elif latest < boundary:
                day = latest
            else:
                day = boundary + timedelta(days=1)
            while day <= boundary and fetched_days < max_days:
                await fetch_and_store(day)
                latest = day
                if backfill_next is not None and backfill_next >= day:
                    backfill_next = day - timedelta(days=1)
                _write_progress(conn, latest, backfill_next, oldest)
                conn.commit()
                day += timedelta(days=1)
            # 初回埋め: 新しい日からさかのぼる。
            while backfill_next is not None \
                    and backfill_next >= oldest \
                    and fetched_days < max_days:
                day = backfill_next
                await fetch_and_store(day)
                backfill_next = day - timedelta(days=1)
                _write_progress(conn, latest, backfill_next, oldest)
                conn.commit()
    except _FetchFailure as e:
        conn.rollback()
        return _failed(
            str(e), fetched_days=fetched_days, stored_rows=stored_rows,
            backfill_remaining_days=_remaining(backfill_next, oldest),
            latest_fetched_date=latest, backfill_next_date=backfill_next)
    except Exception as e:
        conn.rollback()
        return _db_failed(
            e, fetched_days=fetched_days, stored_rows=stored_rows,
            backfill_remaining_days=_remaining(backfill_next, oldest),
            latest_fetched_date=latest, backfill_next_date=backfill_next)
    remaining = _remaining(backfill_next, oldest)
    emit_event("jquants_fins.finished", fetched_days=fetched_days,
               stored_rows=stored_rows,
               backfill_remaining_days=remaining)
    return _summary(
        "ok", fetched_days=fetched_days, stored_rows=stored_rows,
        backfill_remaining_days=remaining,
        latest_fetched_date=latest, backfill_next_date=backfill_next)


async def sync_jquants_fins(*, db=None, api_key=None, today=None,
                            interval_seconds=DEFAULT_INTERVAL_SECONDS,
                            sleep=None, max_days=DEFAULT_MAX_DAYS):
    """差分と初回埋めを1回実行する。失敗・スキップでも例外は投げない。"""
    today = today or datetime.now(JST).date()
    key = os.environ.get("JQUANTS_API_KEY") if api_key is None else api_key
    if not key:
        return _skipped(
            "JQUANTS_API_KEY が未設定のため取得をスキップしました")
    factory = db
    if factory is None:
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            return _skipped(
                "ANALYSIS_DATABASE_URL が未設定のため"
                "取得をスキップしました")
        factory = partial(psycopg.connect, url, row_factory=dict_row,
                          connect_timeout=5)
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    conn = None
    try:
        conn = factory()
        ensure_jquants_schema(conn)
        conn.commit()
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(%s) AS locked",
            (ADVISORY_LOCK_KEY,)).fetchone()["locked"]
        if not locked:
            return _skipped(
                "別のJ-Quants取得が実行中のためスキップしました")
        try:
            return await _sync_locked(
                conn, key, today, interval_seconds, sleep_fn, max_days)
        finally:
            with suppress(Exception):
                conn.rollback()
            conn.execute("SELECT pg_advisory_unlock(%s)",
                         (ADVISORY_LOCK_KEY,))
            conn.commit()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if conn is not None:
            with suppress(Exception):
                conn.rollback()
        return _db_failed(e)
    finally:
        if conn is not None:
            with suppress(Exception):
                conn.close()


async def jquants_loop(*, db=None, api_key=None,
                       interval_seconds=DEFAULT_INTERVAL_SECONDS,
                       sleep=None, now_fn=None, max_cycles=None):
    """常駐ループ。初回埋めが終わるまで短い間隔で続け、以後は
    毎日01:00 JSTに差分を取る。1回の失敗・スキップで落とさない。
    """
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    now = now_fn if now_fn is not None else lambda: datetime.now(JST)
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        try:
            summary = await sync_jquants_fins(
                db=db, api_key=api_key, today=now().date(),
                interval_seconds=interval_seconds, sleep=sleep_fn)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # sync は例外を投げない契約だが、想定外でもループは守る。
            emit_event("jquants_fins.failed", severity="ERROR",
                       reason=f"想定外の失敗（{type(e).__name__}）")
            summary = {"status": "failed"}
        cycles += 1
        if summary["status"] == "ok" \
                and summary.get("backfill_remaining_days"):
            wait = BACKFILL_POLL_SECONDS
        elif summary["status"] == "failed":
            wait = FAILURE_RETRY_SECONDS
        elif summary["status"] == "skipped":
            wait = SKIPPED_RETRY_SECONDS
        else:
            wait = (next_daily_sync_at(now()) - now()).total_seconds()
        await sleep_fn(wait)
