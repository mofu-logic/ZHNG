"""取得の実行状態（実行中・再試行待機中）。

fetch_service.py から切り出した（Issue #441）。状態の実体は
ここに1つだけ置き、更新する側と読む側で共有する。
"""

# ---------------------------------------------------------------------------
# 取得状態（Issue #236）
#
# 「データ取得中」は、取得の実行中に加えて再試行の待機中（再試行が
# 予定されている間）も含む。状態はここに置き、fetch_all
# （fetch_service）と scheduler（fetch_scheduler）が更新し、
# 設定画面と設定 API は fetch_service 経由の fetch_in_progress() で読む。
_fetch_running = False
_retry_scheduled_at = None


def fetch_in_progress():
    """取得の実行中、または再試行の待機中なら True。"""
    return _fetch_running or _retry_scheduled_at is not None


def _set_fetch_running(value):
    global _fetch_running
    _fetch_running = bool(value)


def _set_retry_scheduled(at):
    global _retry_scheduled_at
    _retry_scheduled_at = at
