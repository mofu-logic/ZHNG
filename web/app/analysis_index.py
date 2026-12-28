"""解析コンテナ（analysis-index）の入口（Issue #487）。

役割は「解析データの取得と蓄積」。EDINET開示書類インデックスと
財務系列の抽出（edinet_index.serve）、J-Quants財務サマリーの
蓄積（jquants_fetch.jquants_loop）、J-Quants銘柄マスタの蓄積
（jquants_master_fetch.jquants_master_loop、#502）、J-Quants
日足株価の蓄積（jquants_daily_bars_fetch.jquants_daily_bars_loop、
#542）を別タスクで並行に動かす。銘柄マスタと日足はプラン枠
（5回/分）を分け合うため、同じレートリミッタを共有する。
片方の失敗で他方と常駐ループを落とさないよう、タスクごとに
失敗を記録して再起動する（失敗隔離）。

将来は本体の夜間バッチもこのコンテナへ寄せる方向だが、今回は
移さない（ADR 016）。APIキー（EDINET／J-Quants）はこの
コンテナだけが持ち、webには解析用DBへの読み取り接続だけを渡す。
"""

import argparse
import asyncio
import json
from contextlib import suppress

from app.edinet_index import serve as _edinet_serve
from app.jquants_daily_bars_fetch import (
    jquants_daily_bars_loop as _jquants_daily_bars_loop,
    sync_jquants_daily_bars,
)
from app.jquants_fetch import jquants_loop as _jquants_loop
from app.jquants_fetch import sync_jquants_fins
from app.jquants_master_fetch import (
    jquants_master_loop as _jquants_master_loop,
    sync_jquants_master,
)
from app.jquants_rate_limit import JQuantsRateLimiter
from app.observability import emit_event, setup_stdout_observability
from app.tuning import TUNING

__all__ = ["RESTART_DELAY_SECONDS", "main", "serve"]

# 失敗したタスクの再起動までの待ち時間。値は tuning.toml が正
# （Issue #740）。
RESTART_DELAY_SECONDS = TUNING.analysis_index.restart_delay_seconds


async def _supervise(name, run, sleep_fn):
    """タスクを監視し、失敗したら記録して再起動する。

    正常終了したタスクは再起動しない（常駐タスクは通常戻らない）。
    例外文字列はキー等を含み得るため、型名だけを記録する。
    """
    while True:
        try:
            await run()
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            emit_event("analysis_index.task_failed", severity="ERROR",
                       task=name, reason=type(e).__name__)
            await sleep_fn(RESTART_DELAY_SECONDS)


async def serve(*, edinet_serve=None, jquants_loop=None,
                jquants_master_loop=None, jquants_daily_bars_loop=None,
                sleep=None):
    """EDINETとJ-Quantsの常駐タスクを失敗隔離して並行に動かす。"""
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    # 銘柄マスタと日足は同じプラン枠（5回/分）を分け合うため、
    # 同じレートリミッタを共有して競合しない形にする。
    rate_limiter = JQuantsRateLimiter()
    master_loop = jquants_master_loop or (
        lambda: _jquants_master_loop(rate_limiter=rate_limiter))
    daily_bars_loop = jquants_daily_bars_loop or (
        lambda: _jquants_daily_bars_loop(rate_limiter=rate_limiter))
    tasks = [
        asyncio.create_task(_supervise(
            "edinet", edinet_serve or _edinet_serve, sleep_fn)),
        asyncio.create_task(_supervise(
            "jquants", jquants_loop or _jquants_loop, sleep_fn)),
        asyncio.create_task(_supervise(
            "jquants-master", master_loop, sleep_fn)),
        asyncio.create_task(_supervise(
            "jquants-daily-bars", daily_bars_loop, sleep_fn)),
    ]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task


def main(argv=None):
    """python -m app.analysis_index の入口。成功0・失敗／スキップ1。"""
    parser = argparse.ArgumentParser(
        description="解析データの取得と蓄積（EDINET／J-Quants）")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "serve", help="常駐し、EDINETとJ-Quantsの取得を行う")
    subparsers.add_parser(
        "sync-jquants", help="J-Quantsの差分と初回埋めを1回実行する")
    subparsers.add_parser(
        "sync-jquants-master",
        help="J-Quants銘柄マスタを1回取得する")
    subparsers.add_parser(
        "sync-jquants-daily-bars",
        help="J-Quants日足株価の差分と初回埋めを1回実行する")
    args = parser.parse_args(argv)
    # 構造化ログは標準出力へだけ出す（本体DBの app_logs へは書かない）。
    setup_stdout_observability()
    if args.command == "serve":
        asyncio.run(serve())
        return 0
    if args.command == "sync-jquants-master":
        summary = asyncio.run(sync_jquants_master())
    elif args.command == "sync-jquants-daily-bars":
        summary = asyncio.run(sync_jquants_daily_bars())
    else:
        summary = asyncio.run(sync_jquants_fins())
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if summary["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
