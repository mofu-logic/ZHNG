"""Issue #389: web_search の region 指定と例外時リトライ。

仕様（Issue #389、確定済み）:
1. web_search の ddgs 呼び出しに region="jp-jp" を渡す。
   backend・safesearch 等は変更しない。
2. 検索が例外で失敗した場合のみ 1 回リトライする。結果が返った
   場合（0 件＝空リスト含む、正常応答）はリトライしない。
   ddgs の「No results found」は例外（DDGSException）として
   上がるためリトライ対象になる。
3. リトライ間隔は数秒以内。各試行のタイムアウトは現行の
   検索専用タイムアウト（SEARCH_TIMEOUT_SECONDS、
   Issue #740 で15秒）に従う。
4. ログ: ai_tool.web_search の記録に試行回数を含める
   （成功・失敗いずれも）。属性名は attempts
   （1 = リトライなし、2 = 1 回リトライ後）。
5. 範囲外: web_fetch の変更、backend/safesearch の変更、
   検索 API 差し替え。execute_tool がモデルへ返す文字列の
   形式は変えない。

フェイク境界（契約）: 既存テスト test_ai_builtin_tools_379.py の
FakeDDGS パターンに倣い、app.core.ai_tools の DDGS を
monkeypatch で差し替える（クラス属性 results / error / calls に
加え、呼び出しごとの成否を並べる outcomes で制御する）。
ログは DB を使わず ai_tools.emit_event を monkeypatch で捕捉する。
リトライ間隔で実時間を待たないよう、time.sleep は記録だけして
即時に戻るフェイクに差し替える（実装が ai_tools.time.sleep /
ai_tools.sleep のどちらを使っても無効化できる形にする）。
"""

import time

import pytest

import app.core.ai_tools as ai_tools

try:
    from ddgs.exceptions import DDGSException
except Exception:  # pragma: no cover - ddgs の版差異への保険
    class DDGSException(Exception):
        pass


QUERY = "検索クエリマーカー389"
SEARCH_TITLE = "検索結果タイトルマーカー389"
RESULT_URL = "https://result.example.test/page389"


def _results(count=2):
    return [
        {
            "title": f"{SEARCH_TITLE}{i}",
            "href": f"https://result.example.test/page{i}",
            "body": f"スニペット{i}の内容です",
        }
        for i in range(1, count + 1)
    ]


# ------------------------------------------------------------ fake DDGS

class FakeDDGS:
    """ddgs の DDGS クラスのフェイク（クラス属性でテストが制御）。

    - results: outcomes が無い場合に返す結果
    - error: outcomes が無い場合に毎回送出する例外
    - outcomes: 呼び出しごとの結果の並び。各要素が例外なら送出し、
      それ以外（結果リスト）ならそれを返す。尽きたら results を返す。
    - calls: text/search の呼び出し記録（query と全 kwargs）
    - init_calls: DDGS(...) の呼び出し記録（timeout 検証用）
    """

    results = []
    error = None
    outcomes = None
    calls = []
    init_calls = []

    def __init__(self, *args, **kwargs):
        FakeDDGS.init_calls.append({"args": args, "kwargs": dict(kwargs)})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _run(self, query, *args, **kwargs):
        call = {"query": query, "args": args, "kwargs": dict(kwargs)}
        # 検証しやすいよう代表的な kwargs はトップレベルにも写す
        for key in ("max_results", "region", "backend", "safesearch"):
            if key in kwargs:
                call[key] = kwargs[key]
        FakeDDGS.calls.append(call)
        if FakeDDGS.outcomes is not None:
            if FakeDDGS.outcomes:
                outcome = FakeDDGS.outcomes.pop(0)
                if isinstance(outcome, BaseException):
                    raise outcome
                return list(outcome)
            return list(FakeDDGS.results)
        if FakeDDGS.error is not None:
            raise FakeDDGS.error
        results = list(FakeDDGS.results)
        max_results = kwargs.get("max_results")
        if max_results:
            results = results[:max_results]
        return results

    def text(self, query, *args, **kwargs):
        return self._run(query, *args, **kwargs)

    def search(self, query, *args, **kwargs):
        return self._run(query, *args, **kwargs)


# ------------------------------------------------------------ fixtures

@pytest.fixture()
def fake_search(monkeypatch):
    """DDGS と emit_event と sleep をフェイクに差し替える。

    戻り値は捕捉したイベントと sleep 呼び出しの記録 dict。
    """
    FakeDDGS.results = _results()
    FakeDDGS.error = None
    FakeDDGS.outcomes = None
    FakeDDGS.calls = []
    FakeDDGS.init_calls = []
    monkeypatch.setattr(ai_tools, "DDGS", FakeDDGS)

    captured = {"events": [], "sleeps": []}

    def fake_emit_event(event, severity="INFO", **attributes):
        captured["events"].append(
            {"event": event, "severity": severity,
             "attributes": dict(attributes)})

    monkeypatch.setattr(ai_tools, "emit_event", fake_emit_event)

    def fake_sleep(seconds):
        captured["sleeps"].append(seconds)

    # 実装が `import time; time.sleep(...)` でも
    # `from time import sleep; sleep(...)`（ai_tools.sleep）でも、
    # 実時間を待たずに済むよう両方を差し替える。
    monkeypatch.setattr(time, "sleep", fake_sleep)
    if hasattr(ai_tools, "sleep"):
        monkeypatch.setattr(ai_tools, "sleep", fake_sleep)
    if hasattr(ai_tools, "time"):
        monkeypatch.setattr(ai_tools.time, "sleep", fake_sleep)

    return captured


def _web_search_events(captured):
    return [e for e in captured["events"]
            if e["event"] == "ai_tool.web_search"]


# ------------------------------------------------------------ region

def test_web_search_passes_region_jp_jp(fake_search):
    result = ai_tools.web_search(QUERY)

    assert SEARCH_TITLE in result
    assert len(FakeDDGS.calls) == 1, FakeDDGS.calls
    call = FakeDDGS.calls[0]
    assert call["query"] == QUERY
    assert call["kwargs"].get("region") == "jp-jp", (
        f"ddgs.text に region='jp-jp' が渡されていません: {call}")
    # 既存の引き渡しは変えない（件数上限とタイムアウト）
    assert call["kwargs"].get("max_results") == ai_tools.MAX_SEARCH_RESULTS
    assert FakeDDGS.init_calls, "DDGS が生成されていません"
    assert (FakeDDGS.init_calls[0]["kwargs"].get("timeout")
            == ai_tools.SEARCH_TIMEOUT_SECONDS)


# ------------------------------------------------------------ retry

def test_web_search_retries_once_and_returns_result(fake_search):
    FakeDDGS.outcomes = [RuntimeError("一時的な検索失敗マーカー"), _results()]

    result = ai_tools.web_search(QUERY)

    assert SEARCH_TITLE in result
    assert len(FakeDDGS.calls) == 2, FakeDDGS.calls
    # リトライでも region を渡す
    assert FakeDDGS.calls[1]["kwargs"].get("region") == "jp-jp"
    # リトライ間隔は数秒以内（sleep を使う場合はその範囲であること）
    for seconds in fake_search["sleeps"]:
        assert 0 <= seconds <= 5, seconds


def test_web_search_both_attempts_fail_propagates_and_stops_at_two(
        fake_search):
    FakeDDGS.error = RuntimeError("恒常的な検索失敗マーカー")

    with pytest.raises(RuntimeError, match="恒常的な検索失敗マーカー"):
        ai_tools.web_search(QUERY)

    assert len(FakeDDGS.calls) == 2, (
        f"リトライは1回まで（計2回）のはずです: {len(FakeDDGS.calls)}")


def test_web_search_no_results_exception_is_retried(fake_search):
    # ddgs は「No results found」を DDGSException として上げるため、
    # これは例外扱いでリトライ対象になる
    FakeDDGS.outcomes = [
        DDGSException("No results found."),
        _results(),
    ]

    result = ai_tools.web_search(QUERY)

    assert SEARCH_TITLE in result
    assert len(FakeDDGS.calls) == 2, FakeDDGS.calls


def test_web_search_success_does_not_retry(fake_search):
    result = ai_tools.web_search(QUERY)

    assert SEARCH_TITLE in result
    assert len(FakeDDGS.calls) == 1, FakeDDGS.calls


def test_web_search_empty_results_does_not_retry(fake_search):
    FakeDDGS.results = []

    result = ai_tools.web_search(QUERY)

    assert result == "検索結果がありませんでした"
    assert len(FakeDDGS.calls) == 1, FakeDDGS.calls


# ------------------------------------------------------------ attempts log

def test_execute_tool_logs_attempts_1_without_retry(fake_search):
    result = ai_tools.execute_tool(
        "web_search", {"query": QUERY}, consultation_id=3891)

    assert SEARCH_TITLE in result
    events = _web_search_events(fake_search)
    assert len(events) == 1, events
    attrs = events[0]["attributes"]
    assert attrs.get("consultation_id") == 3891
    assert attrs.get("success") is True
    assert attrs.get("query") == QUERY
    assert attrs.get("attempts") == 1, (
        f"ai_tool.web_search に attempts=1 が記録されていません: {attrs}")


def test_execute_tool_logs_attempts_2_after_retry_success(fake_search):
    FakeDDGS.outcomes = [RuntimeError("一時的な検索失敗マーカー"), _results()]

    result = ai_tools.execute_tool(
        "web_search", {"query": QUERY}, consultation_id=3892)

    assert SEARCH_TITLE in result
    assert len(FakeDDGS.calls) == 2, FakeDDGS.calls
    events = _web_search_events(fake_search)
    assert len(events) == 1, events
    attrs = events[0]["attributes"]
    assert attrs.get("success") is True
    assert attrs.get("attempts") == 2, (
        f"ai_tool.web_search に attempts=2 が記録されていません: {attrs}")


def test_execute_tool_logs_attempts_2_after_retry_failure(fake_search):
    FakeDDGS.error = RuntimeError("恒常的な検索失敗マーカー")

    result = ai_tools.execute_tool(
        "web_search", {"query": QUERY}, consultation_id=3893)

    # execute_tool がモデルへ返す文字列の形式は変えない（エラー文字列）
    assert "エラー" in result
    assert len(FakeDDGS.calls) == 2, FakeDDGS.calls
    events = _web_search_events(fake_search)
    assert len(events) == 1, events
    attrs = events[0]["attributes"]
    assert attrs.get("success") is False
    assert "reason" in attrs
    assert attrs.get("attempts") == 2, (
        f"ai_tool.web_search に attempts=2 が記録されていません: {attrs}")
