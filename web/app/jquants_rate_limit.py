"""J-Quantsのプラン枠（5回/分）を共有するレートリミッタ（#542）。

銘柄マスタ取得と日足株価取得は同じプラン枠を分け合うため、
analysis-indexが1つのリミッタを作って両タスクへ渡し、全リクエスト
がここを通ることで競合しない形にする。財務サマリー取得は専用枠
（60回/分）で別枠のため対象外。

間隔は12秒ちょうどだと滑走窓で6回目が溢れるため、13秒とする。
"""
import asyncio
import time

DEFAULT_INTERVAL_SECONDS = 13.0


class JQuantsRateLimiter:
    """直前のリクエストから間隔が空くまで待つ。並行呼び出しは直列化。"""

    def __init__(self, interval_seconds=DEFAULT_INTERVAL_SECONDS,
                 sleep=None, now_fn=None):
        self.interval_seconds = interval_seconds
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._now = now_fn if now_fn is not None else time.monotonic
        self._lock = asyncio.Lock()
        self._last_request_at = None

    async def wait(self):
        """リクエスト直前に呼ぶ。最初の1回は待たない。"""
        async with self._lock:
            now = self._now()
            if self._last_request_at is not None:
                remaining = self.interval_seconds - (
                    now - self._last_request_at)
                if remaining > 0:
                    await self._sleep(remaining)
                    now = self._now()
            self._last_request_at = now
