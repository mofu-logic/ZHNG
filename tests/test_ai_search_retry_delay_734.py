"""Issue #734: web_search の再試行待ち時間を5秒にする。

仕様（Issue #734、確定済み）:
1. 再試行までの待ち時間は5秒（現行1秒から延長）。
2. 最大試行回数（2回）と1試行あたりのタイムアウトは変えない。
3. 待ちは失敗の種類によらず一律に適用する。

実時間を待たないよう time.sleep は記録だけするフェイクに差し替える。
"""

import time

import app.core.ai_tools as ai_tools

QUERY = "検索クエリマーカー734"


class FakeDDGS:
    """1回目は例外、2回目は結果を返すフェイク。"""

    calls = 0

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def text(self, query, *args, **kwargs):
        FakeDDGS.calls += 1
        if FakeDDGS.calls == 1:
            raise RuntimeError("一時的な検索失敗マーカー734")
        return [{"title": "結果734", "href": "https://example.test/734",
                 "body": "本文734"}]


def test_web_search_retry_delay_is_five_seconds(monkeypatch):
    FakeDDGS.calls = 0
    monkeypatch.setattr(ai_tools, "DDGS", FakeDDGS)
    sleeps = []
    monkeypatch.setattr(time, "sleep", sleeps.append)

    result = ai_tools.web_search(QUERY)

    assert "結果734" in result
    assert FakeDDGS.calls == 2
    assert sleeps == [5], f"再試行待ちは5秒のはずです: {sleeps}"
    assert ai_tools.SEARCH_RETRY_DELAY_SECONDS == 5
    assert ai_tools.SEARCH_MAX_ATTEMPTS == 2
