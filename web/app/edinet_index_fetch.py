"""EDINET書類一覧の取得と蓄積（初期構築・日次差分）。

edinet_index.py から切り出した（Issue #441）。httpx と emit_event と
現在時刻は入口（edinet_index.py）が所有し、テストが
edinet_index.httpx / edinet_index.emit_event / edinet_index.datetime を
差し替える接点を従来どおり効かせるため、呼び出し時点で現在の実体を
引数で渡す。ログ・例外・reason にAPIキー、Subscription-Key、
クエリ付きURL、DB接続URL／パスワードを含めない。
"""

import asyncio
import os
from contextlib import suppress
from datetime import timedelta
from functools import partial

import psycopg
from psycopg.rows import dict_row

from app.edinet_documents import (
    _COLUMNS,
    _UPSERT_SQL,
    ensure_schema,
    parse_documents_payload,
)
from app.tuning import TUNING

DOCUMENTS_URL = "https://api.edinet-fsa.go.jp/api/v2/documents.json"
DEFAULT_INTERVAL_SECONDS = 1.0
# 初期構築と日次差分の排他に使うアドバイザリロックのキー。
ADVISORY_LOCK_KEY = 432001


class _FetchFailure(Exception):
    """1日分の取得失敗。reason はキー等を含まない形に整えて持つ。"""


def _safe_reason(reason, api_key):
    """reason からキーとキー名を取り除く。"""
    return reason.replace(api_key, "***").replace("Subscription-Key", "***")


async def _fetch_day(client, day, api_key, httpx):
    try:
        response = await client.get(DOCUMENTS_URL, params={
            "date": day.isoformat(),
            "type": "2",
            "Subscription-Key": api_key,
        })
    except httpx.HTTPError as e:
        raise _FetchFailure(
            f"EDINET APIへの接続に失敗しました（{type(e).__name__}）")
    if response.status_code != 200:
        raise _FetchFailure(
            f"EDINET APIがHTTP {response.status_code}を返しました")
    try:
        payload = response.json()
    except ValueError:
        raise _FetchFailure("EDINET APIの応答がJSONではありません")
    try:
        return parse_documents_payload(payload)
    except ValueError as e:
        raise _FetchFailure(_safe_reason(str(e), api_key))


def _store_day(conn, documents, day):
    for doc in documents:
        conn.execute(_UPSERT_SQL, [doc[c] for c in _COLUMNS])
    conn.execute(
        "INSERT INTO edinet_index_progress"
        "(id, last_fetched_date, updated_at) VALUES (1, %s, now())"
        " ON CONFLICT(id) DO UPDATE SET"
        " last_fetched_date = EXCLUDED.last_fetched_date,"
        " updated_at = now()",
        (day,))


def _summary(status, fetched_days, stored_documents,
             from_date, to_date, reason):
    return {
        "status": status,
        "fetched_days": fetched_days,
        "stored_documents": stored_documents,
        "from_date": from_date,
        "to_date": to_date,
        "reason": reason,
    }


def _skipped(kind, to_date, reason, emit_event):
    emit_event("edinet_index.skipped", severity="WARNING",
               kind=kind, reason=reason)
    return _summary("skipped", 0, 0, None, to_date, reason)


def _skipped_missing_env(kind, to_date, name, emit_event):
    return _skipped(
        kind, to_date, f"{name} が未設定のため取得をスキップしました", emit_event)


def _db_failed(kind, day, exc, emit_event, fetched_days=0,
               stored_documents=0, from_date=None, to_date=None):
    """解析用DBの失敗を、例外文字列を出さずに失敗として記録する。

    接続失敗の例外文字列には接続URL・パスワードが含まれ得るため、
    理由には例外の型名だけを含める。
    """
    reason = (
        "解析用DBへ接続できないか、蓄積に失敗しました"
        f"（{type(exc).__name__}）。"
        "解析用DBの作成と接続設定を確認してください")
    emit_event("edinet_index.failed", severity="ERROR", kind=kind,
               date=day.isoformat(), reason=reason)
    return _summary("failed", fetched_days, stored_documents,
                    from_date, to_date if to_date is not None else day,
                    reason)


def _ten_years_ago(today):
    try:
        return today.replace(year=today.year - 10)
    except ValueError:  # 2月29日は2月28日
        return today.replace(year=today.year - 10, month=2, day=28)


def _last_fetched_date(conn):
    row = conn.execute(
        "SELECT last_fetched_date FROM edinet_index_progress"
        " WHERE id = 1").fetchone()
    return row["last_fetched_date"] if row else None


async def _fetch_range(conn, kind, key, from_date, today,
                       interval_seconds, sleep_fn, httpx,
                       emit_event):
    """from_date から today まで1日ずつ取得・蓄積する。"""
    emit_event("edinet_index.started", kind=kind,
               from_date=from_date.isoformat(),
               to_date=today.isoformat())
    fetched_days = 0
    stored_documents = 0
    day = from_date
    async with httpx.AsyncClient(
            timeout=TUNING.edinet_index.timeout_seconds) as client:
        while day <= today:
            if fetched_days:
                await sleep_fn(interval_seconds)
            try:
                documents = await _fetch_day(client, day, key, httpx)
            except _FetchFailure as e:
                conn.rollback()
                reason = str(e)
                emit_event("edinet_index.failed",
                           severity="ERROR", kind=kind,
                           date=day.isoformat(), reason=reason)
                return _summary("failed", fetched_days,
                                stored_documents, from_date,
                                today, reason)
            try:
                _store_day(conn, documents, day)
                conn.commit()
            except Exception as e:
                # 蓄積の失敗では進捗を進めず、その日を次回再試行する。
                conn.rollback()
                return _db_failed(
                    kind, day, e, emit_event, fetched_days,
                    stored_documents, from_date, today)
            fetched_days += 1
            stored_documents += len(documents)
            day += timedelta(days=1)
    emit_event("edinet_index.finished", kind=kind,
               fetched_days=fetched_days,
               stored_documents=stored_documents)
    return _summary("ok", fetched_days, stored_documents,
                    from_date, today, None)


async def _sync(kind, *, db, api_key, today, interval_seconds, sleep,
                httpx, emit_event, now_fn):
    today = today or now_fn().date()
    key = os.environ.get("EDINET_API_KEY") if api_key is None else api_key
    if not key:
        return _skipped_missing_env(kind, today, "EDINET_API_KEY",
                                    emit_event)
    factory = db
    if factory is None:
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            return _skipped_missing_env(
                kind, today, "ANALYSIS_DATABASE_URL", emit_event)
        factory = partial(psycopg.connect, url, row_factory=dict_row,
                          connect_timeout=5)
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    # 失敗・スキップでも例外は投げない契約のため、接続・スキーマ
    # 作成・ロック・蓄積・ロック解除の失敗はすべて失敗として返す。
    conn = None
    try:
        conn = factory()
        ensure_schema(conn)
        conn.commit()
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(%s) AS locked",
            (ADVISORY_LOCK_KEY,)).fetchone()["locked"]
        if not locked:
            return _skipped(
                kind, today,
                "別のEDINETインデックス取得が実行中のため"
                "スキップしました", emit_event)
        try:
            progress = _last_fetched_date(conn)
            if kind == "daily" and progress is None:
                return _skipped(
                    kind, today,
                    "初期構築が未実施のため日次差分をスキップしました",
                    emit_event)
            # 前回取得日を含めて再取得する（当日中に提出された書類を
            # 翌日の再取得で拾うため。再取得は冪等）。
            from_date = progress if progress is not None \
                else _ten_years_ago(today)
            return await _fetch_range(
                conn, kind, key, from_date, today,
                interval_seconds, sleep_fn, httpx,
                emit_event)
        finally:
            # 中断したトランザクションを戻してからロックを解除する
            # （コミット済みの場合は何も起きない）。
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
        return _db_failed(kind, today, e, emit_event)
    finally:
        if conn is not None:
            with suppress(Exception):
                conn.close()


async def build_edinet_index(*, db=None, api_key=None, today=None,
                             interval_seconds=DEFAULT_INTERVAL_SECONDS,
                             sleep=None, httpx, emit_event, now_fn):
    """初期構築（過去10年分）またはその再開を1回実行する。"""
    return await _sync("initial", db=db, api_key=api_key, today=today,
                       interval_seconds=interval_seconds, sleep=sleep,
                       httpx=httpx, emit_event=emit_event,
                       now_fn=now_fn)


async def sync_edinet_index_daily(*, db=None, api_key=None, today=None,
                                  interval_seconds=DEFAULT_INTERVAL_SECONDS,
                                  sleep=None, httpx, emit_event, now_fn):
    """日次差分を1回実行する（前回取得日を含めて当日まで）。"""
    return await _sync("daily", db=db, api_key=api_key, today=today,
                       interval_seconds=interval_seconds, sleep=sleep,
                       httpx=httpx, emit_event=emit_event,
                       now_fn=now_fn)
