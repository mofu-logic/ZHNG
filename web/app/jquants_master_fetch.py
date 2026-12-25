"""J-Quants銘柄マスタの取得と蓄積（日次、analysis-index側、#502）。

無料枠は5回/分で、日足株価取得と同じ枠を分け合うため、
analysis-indexが渡す共有レートリミッタを全リクエストが通る。
銘柄マスタは1日1回だけ取得する（同日に取得済みならAPIを
呼ばず、枠も消費しない）。
失敗・スキップは例外にせず理由付き summary で返し、EDINET・
財務サマリー側を落とさない。ログ・reason にAPIキーを含めない。
"""
import asyncio
import os
from contextlib import suppress
from datetime import datetime
from functools import partial

import httpx
import psycopg
from psycopg.rows import dict_row

from app.edinet_index_serve import next_daily_sync_at
from app.jquants_master import (
    MASTER_URL, ensure_master_schema, last_fetched_at,
    parse_master_payload, store_master_rows)
from app.observability import emit_event
from app.timezones import JST
from app.tuning import TUNING

ADVISORY_LOCK_KEY = 502001
# 値は tuning.toml が正（Issue #740）。
FAILURE_RETRY_SECONDS = TUNING.jquants.failure_retry_seconds
SKIPPED_RETRY_SECONDS = TUNING.jquants.skipped_retry_seconds


def _summary(status, stored_rows=0, as_of_date=None, reason=None):
    return {"status": status, "stored_rows": stored_rows,
            "as_of_date": as_of_date, "reason": reason}


def _skipped(reason):
    emit_event("jquants_master.skipped", severity="WARNING",
               reason=reason)
    return _summary("skipped", reason=reason)


def _failed(reason):
    emit_event("jquants_master.failed", severity="ERROR", reason=reason)
    return _summary("failed", reason=reason)


async def _fetch_master(client, api_key, rate_limiter=None):
    """銘柄マスタ全件を1回で取得する。pagination_key があれば辿る。"""
    rows = []
    params = {}
    while True:
        if rate_limiter is not None:
            await rate_limiter.wait()
        try:
            response = await client.get(
                MASTER_URL, params=params,
                headers={"x-api-key": api_key})
        except httpx.HTTPError as e:
            raise ValueError(
                f"J-Quants APIへの接続に失敗しました（{type(e).__name__}）")
        if response.status_code != 200:
            raise ValueError(
                f"J-Quants APIがHTTP {response.status_code}を返しました")
        try:
            payload = response.json()
        except ValueError:
            raise ValueError("J-Quants APIの応答がJSONではありません")
        rows.extend(parse_master_payload(payload))
        pagination_key = payload.get("pagination_key")
        if not pagination_key:
            return rows
        params = {"pagination_key": pagination_key}


async def sync_jquants_master(*, db=None, api_key=None, today=None,
                              rate_limiter=None):
    """銘柄マスタを1回取得して蓄積する。失敗でも例外は投げない。"""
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
    conn = None
    try:
        conn = factory()
        ensure_master_schema(conn)
        conn.commit()
        fetched_at = last_fetched_at(conn)
        if fetched_at is not None and \
                fetched_at.astimezone(JST).date() >= today:
            return _summary("ok", reason="本日取得済みのため省略")
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(%s) AS locked",
            (ADVISORY_LOCK_KEY,)).fetchone()["locked"]
        if not locked:
            return _skipped(
                "別の銘柄マスタ取得が実行中のためスキップしました")
        try:
            async with httpx.AsyncClient(
                    timeout=TUNING.jquants.master_timeout_seconds) as client:
                rows = await _fetch_master(client, key, rate_limiter)
            store_master_rows(conn, rows)
            conn.commit()
        except ValueError as e:
            conn.rollback()
            return _failed(str(e).replace(key, "***"))
        finally:
            with suppress(Exception):
                conn.rollback()
            conn.execute("SELECT pg_advisory_unlock(%s)",
                         (ADVISORY_LOCK_KEY,))
            conn.commit()
        as_of = max(r["as_of_date"] for r in rows)
        emit_event("jquants_master.finished", stored_rows=len(rows),
                   as_of_date=as_of.isoformat())
        return _summary("ok", stored_rows=len(rows), as_of_date=as_of)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if conn is not None:
            with suppress(Exception):
                conn.rollback()
        return _failed(
            "解析用DBへ接続できないか、蓄積に失敗しました"
            f"（{type(e).__name__}）。"
            "解析用DBの作成と接続設定を確認してください")
    finally:
        if conn is not None:
            with suppress(Exception):
                conn.close()


async def jquants_master_loop(*, db=None, api_key=None, sleep=None,
                              now_fn=None, max_cycles=None,
                              rate_limiter=None):
    """常駐ループ。成功後は翌01:00 JST、失敗時は30分後に再試行。"""
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    now = now_fn if now_fn is not None else lambda: datetime.now(JST)
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        try:
            summary = await sync_jquants_master(
                db=db, api_key=api_key, today=now().date(),
                rate_limiter=rate_limiter)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            emit_event("jquants_master.failed", severity="ERROR",
                       reason=f"想定外の失敗（{type(e).__name__}）")
            summary = {"status": "failed"}
        cycles += 1
        if summary["status"] == "failed":
            wait = FAILURE_RETRY_SECONDS
        elif summary["status"] == "skipped":
            wait = SKIPPED_RETRY_SECONDS
        else:
            wait = (next_daily_sync_at(now()) - now()).total_seconds()
        await sleep_fn(wait)
