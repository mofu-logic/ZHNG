"""夜間バッチのスケジューラ。

fetch_service.py から切り出した（Issue #441）。fetch_all と
現在時刻は呼び出し側（fetch_service の薄い包み）が渡す。
テストが fetch_service.fetch_all / fetch_service.datetime を
差し替える接点を従来どおり効かせるためで、実体はここに置く。
"""
import asyncio
import logging
from datetime import timedelta

from app.fetch_state import _set_retry_scheduled
from app.settings import app_config

logger = logging.getLogger("stock-app")


def next_run_at(now, start_time):
    """start_time ("HH:MM") の次回発生時刻を返す。今日のその時刻
    （秒・マイクロ秒は0）が now より後なら今日、そうでなければ翌日。"""
    hour, minute = (int(part) for part in start_time.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


async def scheduler(*, db, lock, fetch_all, now_fn):
    """設定された開始時刻 (fetch_start_time、デフォルト01:00 JST) に
    fetch_all("batch") を実行する。lock は必須 (fetch_all の docstring
    を参照)。待機中は最大60秒ごとに設定を読み直して次回を再計算する
    ので、開始時刻の変更は再起動なしで反映される。設定時刻を過ぎた
    時刻への変更では即時実行せず、次回発生時刻に実行する。
    fetch_all("batch") が例外で落ちた場合は30分後に1回だけ
    fetch_all("batch-retry") で再試行する。再試行予定時刻も通常の
    次回開始時刻と並ぶ「次の予定」として同じループで扱い、待機中の
    60秒ごとの設定読み直しは止めない。再試行が例外で落ちても
    それ以上は再試行せず、例外はログに残す。"""
    retry_at = None
    while True:
        try:
            with db() as conn:
                start_time = app_config(conn)["fetch_start_time"]
            now = now_fn()
            target = next_run_at(now, start_time)
            is_retry = retry_at is not None and retry_at <= target
            if is_retry:
                target = retry_at
            wait_seconds = min(
                max((target - now).total_seconds(), 0), 60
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
                _set_retry_scheduled(None)
            try:
                await fetch_all(note, db=db, lock=lock)
            except Exception:
                logger.exception(failure_message)
                if not is_retry:
                    retry_at = now_fn() + timedelta(minutes=30)
                    _set_retry_scheduled(retry_at)
        except Exception:
            # 設定の読み直しは最大60秒ごとに行うため、一時的なDB障害で
            # 例外がループを抜けるとスケジューラが恒常停止してしまう。
            # 記録してバックオフを挟み、次の反復で回復を待つ。
            logger.exception(
                "scheduler iteration failed; retrying in 60 seconds"
            )
            await asyncio.sleep(60)
