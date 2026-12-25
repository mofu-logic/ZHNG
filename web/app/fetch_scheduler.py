"""夜間バッチのスケジューラ。

fetch_service.py から切り出した（Issue #441）。fetch_all と
現在時刻は呼び出し側（fetch_service の薄い包み）が渡す。
テストが fetch_service.fetch_all / fetch_service.datetime を
差し替える接点を従来どおり効かせるためで、実体はここに置く。

開始時刻は01:00 JST固定（Issue #637）。設定では変更できない。
表示側（保有株一覧・データ更新画面の注記）もこの定数を引く。
"""
import asyncio
import logging
from datetime import timedelta

from app.tuning import TUNING

logger = logging.getLogger("stock-app")

# 夜間バッチの開始時刻（JST）。実行と表示の両方が引く唯一の正。
NIGHTLY_BATCH_START_TIME = "01:00"


def next_run_at(now, start_time):
    """start_time ("HH:MM") の次回発生時刻を返す。今日のその時刻
    （秒・マイクロ秒は0）が now より後なら今日、そうでなければ翌日。"""
    hour, minute = (int(part) for part in start_time.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


async def scheduler(*, db, lock, fetch_all, now_fn):
    """毎日01:00 JST（NIGHTLY_BATCH_START_TIME）に
    fetch_all("batch") を実行する。lock は必須 (fetch_all の docstring
    を参照)。待機中は設定した間隔（tuning.toml の
    fetch_scheduler.poll_interval_seconds）ごとに次回を再計算するので、時計の
    ずれやサスペンドからの復帰でも開始時刻を取りこぼさない。
    fetch_all("batch") が例外で落ちた場合は、設定した待ち時間
    （tuning.toml の fetch_scheduler.batch_retry_delay_seconds）
    の後に1回だけ
    fetch_all("batch-retry") で再試行する。再試行予定時刻も通常の
    次回開始時刻と並ぶ「次の予定」として同じループで扱う。
    再試行が例外で落ちてもそれ以上は再試行せず、例外はログに残す。
    db は fetch_all へ渡すためだけに受け取る。"""
    retry_at = None
    while True:
        try:
            now = now_fn()
            target = next_run_at(now, NIGHTLY_BATCH_START_TIME)
            is_retry = retry_at is not None and retry_at <= target
            if is_retry:
                target = retry_at
            wait_seconds = min(
                max((target - now).total_seconds(), 0),
                TUNING.fetch_scheduler.poll_interval_seconds,
            )
            await asyncio.sleep(wait_seconds)
            if now_fn() < target:
                continue
            note = "batch-retry" if is_retry else "batch"
            failure_message = (
                "scheduled fetch retry failed"
                if is_retry
                else "scheduled fetch failed"
            )
            if is_retry:
                retry_at = None
            try:
                await fetch_all(note, db=db, lock=lock)
            except Exception:
                logger.exception(failure_message)
                if not is_retry:
                    retry_at = now_fn() + timedelta(
                        seconds=TUNING.fetch_scheduler
                        .batch_retry_delay_seconds)
        except Exception:
            # 一時的な障害で例外がループを抜けるとスケジューラが
            # 恒常停止してしまう。記録してバックオフを挟み、次の
            # 反復で回復を待つ。
            logger.exception(
                "scheduler iteration failed; retrying in %s seconds",
                TUNING.fetch_scheduler.error_retry_delay_seconds,
            )
            await asyncio.sleep(
                TUNING.fetch_scheduler.error_retry_delay_seconds)
