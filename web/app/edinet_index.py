"""EDINET開示書類インデックスの入口（Issue #432 PR1、分割は #441）。

EDINET API v2 の書類一覧を日付単位で取得し、解析用DB
（stock_analysis）の edinet_documents へ蓄積する。取得は web 本体
とは別の compose サービス（analysis-index）が担い、APIキーはその
サービス側だけが持つ。web 側は解析用DBへの読み取り経路
（search_edinet_documents_from_env）だけを持つ。

関心事ごとの実体は分割先モジュールに置く。
- 書類の解析・スキーマ・検索: edinet_documents.py
- 取得と蓄積（初期構築・日次差分）: edinet_index_fetch.py
- 常駐ループ（日次差分と抽出ジョブ）: edinet_index_serve.py

このモジュールは従来の app.edinet_index 経由の import と
`python -m app.edinet_index` の入口を持つ。テストが差し替える境界
（httpx / emit_event / datetime）はここに置き、分割先へは呼び出し
時点でこのモジュールの名前を渡す。

構成の判断は docs/adr/011-edinet-analysis-service.md を参照。
解析用DBのスキーマは本体Alembicに入れず、ensure_schema が冪等に
作成する。ログ・例外・reason にAPIキー、Subscription-Key、
クエリ付きURL、DB接続URL／パスワードを含めない。
"""

import argparse
import asyncio
import json
from datetime import datetime

import httpx

from app.edinet_documents import (
    ensure_schema as ensure_schema,
    normalize_stock_code as normalize_stock_code,
    parse_documents_payload as parse_documents_payload,
    search_edinet_documents as search_edinet_documents,
    search_edinet_documents_from_env as search_edinet_documents_from_env,
)
from app.edinet_index_fetch import (
    ADVISORY_LOCK_KEY as ADVISORY_LOCK_KEY,
    DEFAULT_INTERVAL_SECONDS as DEFAULT_INTERVAL_SECONDS,
    DOCUMENTS_URL as DOCUMENTS_URL,
)
from app.edinet_index_fetch import (
    build_edinet_index as _build_edinet_index_impl,
)
from app.edinet_index_fetch import (
    sync_edinet_index_daily as _sync_edinet_index_daily_impl,
)
from app.edinet_index_serve import next_daily_sync_at as next_daily_sync_at
from app.edinet_index_serve import serve as _serve_impl
from app.edinet_index_serve import _job_loop as _job_loop_impl
from app.observability import emit_event, setup_stdout_observability
from app.timezones import JST

__all__ = [
    "ADVISORY_LOCK_KEY", "DEFAULT_INTERVAL_SECONDS", "DOCUMENTS_URL",
    "build_edinet_index", "ensure_schema", "main", "next_daily_sync_at",
    "normalize_stock_code", "parse_documents_payload",
    "search_edinet_documents", "search_edinet_documents_from_env", "serve",
    "sync_edinet_index_daily",
]


def _now_jst():
    return datetime.now(JST)


async def build_edinet_index(*, db=None, api_key=None, today=None,
                             interval_seconds=DEFAULT_INTERVAL_SECONDS,
                             sleep=None):
    """初期構築（過去10年分）またはその再開を1回実行する。"""
    return await _build_edinet_index_impl(
        db=db, api_key=api_key, today=today,
        interval_seconds=interval_seconds, sleep=sleep,
        httpx=httpx, emit_event=emit_event, now_fn=_now_jst)


async def sync_edinet_index_daily(*, db=None, api_key=None, today=None,
                                  interval_seconds=DEFAULT_INTERVAL_SECONDS,
                                  sleep=None):
    """日次差分を1回実行する（前回取得日を含めて当日まで）。"""
    return await _sync_edinet_index_daily_impl(
        db=db, api_key=api_key, today=today,
        interval_seconds=interval_seconds, sleep=sleep,
        httpx=httpx, emit_event=emit_event, now_fn=_now_jst)


async def _job_loop(*, db, api_key, interval_seconds, sleep,
                    job_poll_seconds, job_sleep):
    """財務系列の抽出ジョブを常駐ループと並行して処理する。"""
    return await _job_loop_impl(
        db=db, api_key=api_key, interval_seconds=interval_seconds,
        sleep=sleep, job_poll_seconds=job_poll_seconds,
        job_sleep=job_sleep, emit_event=emit_event)


async def serve(*, db=None, api_key=None,
                interval_seconds=DEFAULT_INTERVAL_SECONDS,
                sleep=None, now_fn=None, max_cycles=None,
                job_poll_seconds=5, job_sleep=None):
    """常駐ループ。起動時に初期構築（再開含む）、以後は毎日01:00に
    日次差分を実行する。1回の失敗・スキップでループを落とさない。"""
    return await _serve_impl(
        db=db, api_key=api_key, interval_seconds=interval_seconds,
        sleep=sleep, now_fn=now_fn if now_fn is not None else _now_jst,
        max_cycles=max_cycles, job_poll_seconds=job_poll_seconds,
        job_sleep=job_sleep, emit_event=emit_event,
        build_edinet_index=build_edinet_index,
        sync_edinet_index_daily=sync_edinet_index_daily,
        datetime=datetime)


def main(argv=None):
    """python -m app.edinet_index の入口。成功0・失敗／スキップ1。"""
    parser = argparse.ArgumentParser(
        description="EDINET開示書類インデックスの取得")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
            ("build", "初期構築（過去10年分）または再開を1回実行する"),
            ("sync-daily", "日次差分を1回実行する"),
            ("serve", "常駐し、初期構築の再開と日次差分を行う")):
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--interval-seconds", type=float,
                         default=DEFAULT_INTERVAL_SECONDS,
                         help="リクエスト間隔（秒）")
    args = parser.parse_args(argv)
    # 構造化ログは標準出力へだけ出す（本体DBの app_logs へは書かない）。
    setup_stdout_observability()
    if args.command == "serve":
        asyncio.run(serve(interval_seconds=args.interval_seconds))
        return 0
    run = build_edinet_index if args.command == "build" \
        else sync_edinet_index_daily
    summary = asyncio.run(run(interval_seconds=args.interval_seconds))
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if summary["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
