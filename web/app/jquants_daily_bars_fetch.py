"""J-Quants日足株価の取得と蓄積（差分・初回埋め・常駐ループ、#542）。

analysis-indexの常駐ループに別タスクで相乗りし、財務サマリー
取得と同じ型（日付単位・進捗保存・日ごとコミット・失敗隔離・
アドバイザリロック）で取得する。失敗・スキップは例外にせず
理由付き summary で返し、ログにも記録する。ログ・例外・reasonに
APIキー、DB接続URL／パスワードを含めない。

レート制限はプラン枠5回/分で、銘柄マスタ取得と同じ枠を分け合う。
analysis-indexが共有レートリミッタを渡し、全リクエストがそれを
通る。リミッタなしで単独実行する場合は interval_seconds の間隔を
リクエスト間に空ける。

進捗は解析用DBの jquants_daily_bars_progress（単一行）に保存する。
- latest_fetched_date: 取得済みの最新の日付（差分の起点）
- backfill_next_date: 初回埋めで次に取る日付（新しい日から遡る）
- backfill_from_date: 初回埋めの最古日（開始時点の境界の2年前。
  取得可能範囲が進んで範囲外になった分は、現在の境界の2年前へ
  切り上げる。#645）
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
from app.jquants_daily_bars import (
    DAILY_BARS_URL, DEFAULT_INTERVAL_SECONDS, available_to,
    backfill_from, ensure_daily_bars_schema, parse_daily_bars_payload,
    store_daily_bars_rows)
from app.observability import emit_event
from app.timezones import JST
from app.tuning import TUNING

# 初期構築・差分の排他に使うアドバイザリロックのキー
# （財務サマリー487001・銘柄マスタ502001とは別）。
ADVISORY_LOCK_KEY = 542001
# 1回の実行で取る日数の上限。13秒間隔では60日で約13分かかり、
# 初回埋め（約730日）は進捗保存つきで十数回に分かれて進む。
# 失敗時の再試行と進捗ログの粒度、ロック保持時間の釣り合いで決めた。
DEFAULT_MAX_DAYS = 60
# 常駐ループの待ち時間。初回埋めの途中は短く、失敗時は長く空け、
# 完了後は翌01:00 JSTに差分（境界日の1日分）を取る。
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
    emit_event("jquants_daily_bars.skipped", severity="WARNING",
               reason=reason)
    return _summary("skipped", reason=reason)


def _failed(reason, **kwargs):
    emit_event("jquants_daily_bars.failed", severity="ERROR",
               reason=reason)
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
    """1日分を全銘柄取得する。pagination_key があれば辿る。"""
    rows = []
    params = {"date": day.isoformat()}
    while True:
        await pace()
        try:
            response = await client.get(
                DAILY_BARS_URL, params=params,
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
            page_rows = parse_daily_bars_payload(payload)
        except ValueError as e:
            raise _FetchFailure(str(e).replace(api_key, "***"))
        # 要求日と違う日付の行が1件でもあれば、その日全体を失敗と
        # する。成功として進捗を進めると、要求日が未取得のまま
        # 通過して二度と取り直されず、恒久的な穴になるため。
        # 空応答（休場日）は不一致ではないので従来どおり進める。
        mismatched = next(
            (row["bar_date"] for row in page_rows
             if row["bar_date"] != day), None)
        if mismatched is not None:
            raise _FetchFailure(
                "J-Quants APIの応答の日付が要求日と一致しません"
                f"（要求 {day.isoformat()}、"
                f"応答 {mismatched.isoformat()}）")
        rows.extend(page_rows)
        pagination_key = payload.get("pagination_key")
        if not pagination_key:
            return rows
        params = {"date": day.isoformat(),
                  "pagination_key": pagination_key}


def _read_progress(conn):
    return conn.execute(
        "SELECT latest_fetched_date, backfill_next_date,"
        " backfill_from_date FROM jquants_daily_bars_progress"
        " WHERE id = 1").fetchone()


def _write_progress(conn, latest, backfill_next, backfill_from_date):
    conn.execute(
        "INSERT INTO jquants_daily_bars_progress"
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


def _clamp_oldest_to_window(conn, latest, backfill_next, oldest,
                            boundary):
    """未完了の初回埋めの最古日を取得可能範囲へ切り上げて保存する。

    無料枠の取得可能範囲（過去2年・12週間遅延）は日々進むため、
    開始時は範囲内だった最古日が、初回埋めの途中で範囲外になる
    ことがある。範囲外の日付を要求するとHTTP 400で失敗し続ける
    ため、最古日を現在の取得可能範囲の最古日（境界の2年前）へ
    切り上げる。残りが全て範囲外なら残り0となり、初回埋め完了
    として差分取得へ移行する（#645）。完了済みの進捗は書き換え
    ない。
    """
    window_oldest = backfill_from(boundary)
    if backfill_next is None or backfill_next < oldest \
            or oldest >= window_oldest:
        return oldest
    _write_progress(conn, latest, backfill_next, window_oldest)
    conn.commit()
    emit_event("jquants_daily_bars.backfill_clamped",
               severity="WARNING",
               previous_backfill_from_date=oldest.isoformat(),
               backfill_from_date=window_oldest.isoformat(),
               backfill_next_date=backfill_next.isoformat())
    return window_oldest


async def _sync_locked(conn, key, today, interval_seconds, sleep_fn,
                       max_days, rate_limiter):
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
    oldest = _clamp_oldest_to_window(
        conn, latest, backfill_next, oldest, boundary)
    emit_event("jquants_daily_bars.started",
               available_to=boundary.isoformat(),
               backfill_remaining_days=_remaining(backfill_next, oldest))

    requests = 0

    async def pace():
        # 共有リミッタがあれば全リクエストがそれを通る。なければ
        # リクエスト間だけ空け、最初の前と最後の後には空けない。
        nonlocal requests
        if rate_limiter is not None:
            await rate_limiter.wait()
        elif requests:
            await sleep_fn(interval_seconds)
        requests += 1

    fetched_days = 0
    stored_rows = 0

    async def fetch_and_store(day):
        nonlocal fetched_days, stored_rows
        rows = await _fetch_day(client, day, key, pace)
        store_daily_bars_rows(conn, rows)
        fetched_days += 1
        stored_rows += len(rows)

    try:
        async with httpx.AsyncClient(
                timeout=TUNING.jquants.daily_bars_timeout_seconds) as client:
            # 差分: 取得済みの最新日の翌日から境界まで。初回は
            # 境界の日を先に取り、最新分を使えるようにする。
            # 境界まで取得済みなら差分はない（境界の日は12週間
            # 前のもので確定しており、再取得は不要）。
            if latest is None:
                day = boundary
            else:
                day = latest + timedelta(days=1)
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
    emit_event("jquants_daily_bars.finished", fetched_days=fetched_days,
               stored_rows=stored_rows,
               backfill_remaining_days=remaining)
    return _summary(
        "ok", fetched_days=fetched_days, stored_rows=stored_rows,
        backfill_remaining_days=remaining,
        latest_fetched_date=latest, backfill_next_date=backfill_next)


async def sync_jquants_daily_bars(
        *, db=None, api_key=None, today=None,
        interval_seconds=DEFAULT_INTERVAL_SECONDS, sleep=None,
        max_days=DEFAULT_MAX_DAYS, rate_limiter=None):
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
        ensure_daily_bars_schema(conn)
        conn.commit()
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(%s) AS locked",
            (ADVISORY_LOCK_KEY,)).fetchone()["locked"]
        if not locked:
            return _skipped(
                "別の日足株価取得が実行中のためスキップしました")
        try:
            return await _sync_locked(
                conn, key, today, interval_seconds, sleep_fn, max_days,
                rate_limiter)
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


async def jquants_daily_bars_loop(
        *, db=None, api_key=None, sleep=None, now_fn=None,
        max_cycles=None, rate_limiter=None):
    """常駐ループ。初回埋めが終わるまで短い間隔で続け、以後は
    毎日01:00 JSTに差分を取る。1回の失敗・スキップで落とさない。
    """
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    now = now_fn if now_fn is not None else lambda: datetime.now(JST)
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        try:
            summary = await sync_jquants_daily_bars(
                db=db, api_key=api_key, today=now().date(),
                sleep=sleep_fn, rate_limiter=rate_limiter)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # sync は例外を投げない契約だが、想定外でもループは守る。
            emit_event("jquants_daily_bars.failed", severity="ERROR",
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
