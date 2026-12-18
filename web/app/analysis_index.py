"""解析コンテナ（analysis-index）の入口（Issue #487）。

役割は「解析データの取得と蓄積」。EDINET開示書類インデックスと
財務系列の抽出（edinet_index.serve）、J-Quants財務サマリーの
蓄積（jquants_fetch.jquants_loop）、J-Quants銘柄マスタの蓄積
（jquants_master_fetch.jquants_master_loop、#502）を別タスクで
並行に動かす。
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
from app.jquants_fetch import jquants_loop as _jquants_loop
from app.jquants_fetch import sync_jquants_fins
from app.jquants_master_fetch import (
    jquants_master_loop as _jquants_master_loop,
    sync_jquants_master,
)
from app.observability import emit_event, setup_stdout_observability

# 失敗したタスクの再起動までの待ち時間（秒）。
RESTART_DELAY_SECONDS = 60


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
                jquants_master_loop=None, sleep=None):
    """EDINETとJ-Quantsの常駐タスクを失敗隔離して並行に動かす。"""
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    tasks = [
        asyncio.create_task(_supervise(
            "edinet", edinet_serve or _edinet_serve, sleep_fn)),
        asyncio.create_task(_supervise(
            "jquants", jquants_loop or _jquants_loop, sleep_fn)),
        asyncio.create_task(_supervise(
            "jquants-master",
            jquants_master_loop or _jquants_master_loop, sleep_fn)),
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
    args = parser.parse_args(argv)
    # 構造化ログは標準出力へだけ出す（本体DBの app_logs へは書かない）。
    setup_stdout_observability()
    if args.command == "serve":
        asyncio.run(serve())
        return 0
    if args.command == "sync-jquants-master":
        summary = asyncio.run(sync_jquants_master())
    else:
        summary = asyncio.run(sync_jquants_fins())
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if summary["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
