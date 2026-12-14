"""Issue #470: AI相談の生成ストリーミング化と停止時の接続切断。

仕様:
- 生成リクエストは stream=true で送り、SSE チャンクを少しずつ
  受け取って、従来の非ストリーミング応答と同じ形（choices[0].
  message の content / tool_calls、usage、finish_reason）に
  組み立てる。トークン使用量を維持するため
  stream_options.include_usage=true も送る。
- 生成中に取消を検知したら接続（応答・クライアント）を閉じ、
  ConsultationCancelled で即座に解放される。チャンクが来ない
  間（初回トークン待ち等）でも検知できること。
- 全体の制限時間（timeout）はストリーミングでも従来どおり
  生成全体に効き、超過したら接続を閉じてタイムアウトとして
  失敗する。
- ストリーミングに対応せず JSON をそのまま返す接続先は、
  従来形式の応答として受け取る（フォールバック）。エラー応答
  では再送せず、従来どおり失敗として確定させる。
- 取消の確定・表示・ログは現行のまま（#466 のテストが担保）。

実ネットワーク・実時刻に依存しない（httpx はフェイクに差し替え、
待ちはイベントで制御する。ポーリング間隔ぶんの実時間だけが
かかる）。
"""
import json
import threading
import time

import httpx
import pytest

from app.core import ai_chat_client as chat
from app.core import ai_consultation as ac

CONN = {"endpoint": "https://ai.example.test/v1", "api_key": "test-key",
        "model": "fake-model-1", "timeout_seconds": 600}
MESSAGES = [{"role": "user", "content": "質問マーカー"}]


def _sse(payload):
    return "data: " + json.dumps(payload, ensure_ascii=False)


def _chunk(delta=None, finish_reason=None, usage=None):
    body = {"choices": [{"index": 0, "delta": delta or {},
                         "finish_reason": finish_reason}]}
    if usage is not None:
        body["usage"] = usage
    return _sse(body)


class _StreamResponse:
    """httpx のストリーミング応答のフェイク。"""

    def __init__(self, lines=(), status_code=200, payload=None,
                 content_type="text/event-stream", block_event=None,
                 close_error=None):
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self._lines = list(lines)
        self._payload = payload
        self._block_event = block_event
        self._close_error = close_error
        self.closed = False
        self.read_called = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def iter_lines(self):
        for line in self._lines:
            yield line
        if self._block_event is not None:
            self._block_event.wait()

    def read(self):
        self.read_called = True
        return b""

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def close(self):
        self.closed = True
        if self._close_error is not None:
            raise self._close_error


class _FakeStreamClient:
    """httpx.Client のフェイク。stream() の応答／例外を脚本で返す。"""

    def __init__(self, response=None, exc=None, block_event=None):
        self.response = response
        self.exc = exc
        self.block_event = block_event
        self.requests = []
        self.closed = False
        self.client_kwargs = {}

    def install(self, monkeypatch):
        fake = self

        class FakeClient:
            def __init__(self, *a, **k):
                fake.client_kwargs = k

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def stream(self, method, url, json=None, headers=None, **k):
                fake.requests.append(
                    {"method": method, "url": url, "json": json,
                     "headers": dict(headers or {})})
                if fake.block_event is not None:
                    fake.block_event.wait()
                if fake.exc is not None:
                    raise fake.exc
                return fake.response

            def close(self):
                fake.closed = True

        monkeypatch.setattr(httpx, "Client", FakeClient)
        return fake


def _post(monkeypatch, fake, **kwargs):
    fake.install(monkeypatch)
    return chat.post_chat(CONN, MESSAGES, **kwargs)


# ------------------------------------------------------------ 組み立て

def test_streaming_request_and_content_assembly(monkeypatch):
    lines = [
        ": keep-alive",
        "event: message",
        "",
        _chunk({"role": "assistant", "content": "結論は"}),
        _chunk({"content": "保有継続"}),
        _chunk({"content": None}),
        _chunk({}, finish_reason="stop"),
        _sse({"choices": [], "usage": {"prompt_tokens": 11,
                                        "completion_tokens": 7}}),
        "data: [DONE]",
    ]
    fake = _FakeStreamClient(_StreamResponse(lines))
    body = _post(monkeypatch, fake, tools=[{"type": "function"}])
    payload = fake.requests[0]["json"]
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["model"] == "fake-model-1"
    assert payload["messages"] == MESSAGES
    assert payload["tools"] == [{"type": "function"}]
    assert fake.requests[0]["headers"]["Authorization"] == "Bearer test-key"
    assert body["choices"][0]["message"] == {
        "role": "assistant", "content": "結論は保有継続"}
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"] == {"prompt_tokens": 11, "completion_tokens": 7}
    assert ac._extract_answer(body) == "結論は保有継続"
    stats = ac._new_stats()
    ac._accumulate_usage(stats, body)
    assert stats["input_tokens"] == 11 and stats["output_tokens"] == 7


def test_streaming_tool_calls_assembly(monkeypatch):
    lines = [
        _chunk({"role": "assistant", "content": None, "tool_calls": [
            {"index": 0, "id": "call_1", "type": "function",
             "function": {"name": "calculate", "arguments": ""}}]}),
        _chunk({"tool_calls": [
            {"index": 0, "function": {"arguments": "{\"expression\":"}}]}),
        _chunk({"tool_calls": [
            {"index": 0, "function": {"arguments": " \"1+1\"}"}},
            {"index": 1, "id": "call_2", "type": "function",
             "function": {"name": "web_search",
                          "arguments": "{\"query\": \"x\"}"}}]}),
        _chunk({}, finish_reason="tool_calls"),
        "data: [DONE]",
    ]
    fake = _FakeStreamClient(_StreamResponse(lines))
    body = _post(monkeypatch, fake)
    message = body["choices"][0]["message"]
    assert message["content"] is None
    assert message["tool_calls"] == [
        {"id": "call_1", "type": "function",
         "function": {"name": "calculate",
                      "arguments": "{\"expression\": \"1+1\"}"}},
        {"id": "call_2", "type": "function",
         "function": {"name": "web_search",
                      "arguments": "{\"query\": \"x\"}"}},
    ]
    assert body["choices"][0]["finish_reason"] == "tool_calls"


def test_streaming_reasoning_content_assembly(monkeypatch):
    lines = [
        _chunk({"reasoning_content": "考え中"}),
        _chunk({"reasoning_content": "…", "content": "回答"}),
        "data: [DONE]",
    ]
    fake = _FakeStreamClient(_StreamResponse(lines))
    body = _post(monkeypatch, fake)
    message = body["choices"][0]["message"]
    assert message["reasoning_content"] == "考え中…"
    assert message["content"] == "回答"


def test_streaming_empty_stream(monkeypatch):
    fake = _FakeStreamClient(_StreamResponse(["data: [DONE]"]))
    body = _post(monkeypatch, fake)
    assert body["choices"][0]["message"]["content"] is None
    with pytest.raises(RuntimeError):
        ac._extract_answer(body)


def test_streaming_error_chunk(monkeypatch):
    lines = [
        _chunk({"content": "途中"}),
        _sse({"error": {"message": "upstream exploded mid-stream"}}),
    ]
    fake = _FakeStreamClient(_StreamResponse(lines))
    with pytest.raises(RuntimeError, match="upstream exploded"):
        _post(monkeypatch, fake)


def test_streaming_error_chunk_without_message(monkeypatch):
    fake = _FakeStreamClient(_StreamResponse([_sse({"error": {}})]))
    with pytest.raises(RuntimeError, match="詳細不明"):
        _post(monkeypatch, fake)


def test_streaming_tool_call_without_index(monkeypatch):
    lines = [
        _chunk({"tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "calculate",
                          "arguments": "{\"expression\": \"2+2\"}"}}]}),
        "data: [DONE]",
    ]
    fake = _FakeStreamClient(_StreamResponse(lines))
    body = _post(monkeypatch, fake)
    calls = body["choices"][0]["message"]["tool_calls"]
    assert calls[0]["function"]["name"] == "calculate"


def test_streaming_invalid_chunk(monkeypatch):
    fake = _FakeStreamClient(_StreamResponse(["data: {not json"]))
    with pytest.raises(RuntimeError, match="不正"):
        _post(monkeypatch, fake)


# ------------------------------------------------------------ 取消・制限

def test_cancel_while_waiting_for_next_chunk(monkeypatch):
    """チャンクが来ない間でも取消を検知し、接続を閉じて止まる。"""
    block = threading.Event()
    response = _StreamResponse(
        [_chunk({"content": "途中"})], block_event=block)
    fake = _FakeStreamClient(response)
    checks = {"n": 0}

    def is_cancelled():
        checks["n"] += 1
        return checks["n"] >= 3

    started = time.monotonic()
    try:
        with pytest.raises(ac.ConsultationCancelled):
            _post(monkeypatch, fake, is_cancelled=is_cancelled)
    finally:
        block.set()
    assert time.monotonic() - started < 5
    assert response.closed
    assert fake.closed


def test_cancel_before_request_sends_nothing(monkeypatch):
    fake = _FakeStreamClient(_StreamResponse(["data: [DONE]"]))
    with pytest.raises(ac.ConsultationCancelled):
        _post(monkeypatch, fake, is_cancelled=lambda: True)
    assert fake.requests == []


def test_cancel_while_waiting_for_response_headers(monkeypatch):
    """応答ヘッダ待ち（初回トークン前）でも取消で解放される。"""
    block = threading.Event()
    fake = _FakeStreamClient(
        _StreamResponse(["data: [DONE]"]), block_event=block)
    checks = {"n": 0}

    def is_cancelled():
        checks["n"] += 1
        return checks["n"] >= 3

    try:
        with pytest.raises(ac.ConsultationCancelled):
            _post(monkeypatch, fake, is_cancelled=is_cancelled)
    finally:
        block.set()
    assert fake.closed


def test_cancel_close_failure_still_raises_cancelled(monkeypatch):
    block = threading.Event()
    response = _StreamResponse(
        [], block_event=block, close_error=OSError("close failed"))
    fake = _FakeStreamClient(response)
    checks = {"n": 0}

    def is_cancelled():
        checks["n"] += 1
        return checks["n"] >= 2

    try:
        with pytest.raises(ac.ConsultationCancelled):
            _post(monkeypatch, fake, is_cancelled=is_cancelled)
    finally:
        block.set()


def test_deadline_exceeded_closes_connection(monkeypatch):
    block = threading.Event()
    response = _StreamResponse(
        [_chunk({"content": "途中"})], block_event=block)
    fake = _FakeStreamClient(response)
    try:
        with pytest.raises(RuntimeError, match="タイムアウト"):
            _post(monkeypatch, fake, timeout=0.3,
                  is_cancelled=lambda: False)
    finally:
        block.set()
    assert response.closed


def test_non_positive_timeout_sends_nothing(monkeypatch):
    fake = _FakeStreamClient(_StreamResponse(["data: [DONE]"]))
    with pytest.raises(RuntimeError, match="タイムアウト"):
        _post(monkeypatch, fake, timeout=0)
    assert fake.requests == []


# ------------------------------------------------------------ 接続先の差異

def test_json_response_fallback(monkeypatch):
    """stream を無視して JSON を返す接続先は従来形式で受け取る。"""
    payload = {"choices": [{"message": {"role": "assistant",
                                         "content": "一括回答"}}],
               "usage": {"prompt_tokens": 3, "completion_tokens": 2}}
    response = _StreamResponse(
        payload=payload, content_type="application/json; charset=utf-8")
    fake = _FakeStreamClient(response)
    body = _post(monkeypatch, fake)
    assert body == payload
    assert response.read_called


def test_json_response_invalid(monkeypatch):
    response = _StreamResponse(
        payload=ValueError("not json"), content_type="application/json")
    fake = _FakeStreamClient(response)
    with pytest.raises(RuntimeError, match="不正"):
        _post(monkeypatch, fake)


def test_http_error_status(monkeypatch):
    response = _StreamResponse(
        status_code=500,
        payload={"error": {"message": "fake upstream exploded 500"}},
        content_type="application/json")
    fake = _FakeStreamClient(response)
    with pytest.raises(RuntimeError, match="500.*exploded"):
        _post(monkeypatch, fake)


def test_connect_error(monkeypatch):
    fake = _FakeStreamClient(exc=httpx.ConnectError(
        "boom", request=httpx.Request("POST", "https://ai.example.test")))
    with pytest.raises(RuntimeError, match="接続できませんでした"):
        _post(monkeypatch, fake)


def test_read_timeout_error(monkeypatch):
    fake = _FakeStreamClient(exc=httpx.ReadTimeout(
        "timed out", request=httpx.Request("POST", "https://ai.example.test")))
    with pytest.raises(RuntimeError, match="タイムアウト"):
        _post(monkeypatch, fake)


# ------------------------------------------------------------ 配線

def test_timed_post_chat_passes_is_cancelled(monkeypatch):
    seen = {}

    def fake_post(connection, messages, tools=None, timeout=None,
                  is_cancelled=None):
        seen["is_cancelled"] = is_cancelled
        return {"choices": [{"message": {"content": "回答"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 4}}

    monkeypatch.setattr(ac, "_post_chat", fake_post)
    stats = ac._new_stats()
    sentinel = lambda: False  # noqa: E731
    body, _elapsed = ac._timed_post_chat(
        CONN, MESSAGES, stats, is_cancelled=sentinel)
    assert seen["is_cancelled"] is sentinel
    assert stats["input_tokens"] == 5 and stats["output_tokens"] == 4


def test_runner_passes_is_cancelled_to_generation(monkeypatch):
    """実行ループが取消判定を生成呼び出しへ渡し、取消例外を伝える。"""
    seen = {}

    def fake_timed(connection, messages, stats, tools=None, timeout=None,
                   is_cancelled=None):
        seen["is_cancelled"] = is_cancelled
        raise ac.ConsultationCancelled("相談が取り消されました")

    monkeypatch.setattr(ac, "_timed_post_chat", fake_timed)
    monkeypatch.setattr(ac, "emit_event", lambda name, **kw: None)
    sentinel = lambda: False  # noqa: E731
    with pytest.raises(ac.ConsultationCancelled):
        ac._run_with_tools(
            CONN, MESSAGES, 470, time.monotonic(), [0], ac._new_stats(),
            is_cancelled=sentinel)
    assert seen["is_cancelled"] is sentinel
