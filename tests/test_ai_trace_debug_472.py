"""Issue #472: AI相談の生成トレース（一時デバッグ）の契約テスト。

仕様:
- app.core.ai_chat_client.post_chat は任意引数 trace_label=None を
  受け取る。trace_label が与えられたとき、環境変数
  AI_CONSULTATION_TRACE_DIR（未設定時はカレントディレクトリの
  debug-traces）配下に、ラベルと開始時刻を含むファイルを作り、
  ヘッダ（ラベル・開始時刻）を書く。画面・DBへの保存はしない。
- ストリームのチャンクで content / reasoning_content の断片が
  届くたび、フィールド名（content / reasoning_content）を含む
  見出し付きで逐次追記し flush する。生成が途中で止まっても、
  そこまでに届いた断片がファイルに残る。
- 非ストリーミングJSON応答（body）の場合も、本文と思考があれば
  同じく見出し付きで追記する。
- 孤立サロゲートを含む断片・応答でも例外を外へ出さず、生成結果は
  通常どおり返り、後続の断片もトレースに残る。トレースの
  ディレクトリとファイルは所有者のみ（0700 / 0600）にする。
- トレース先が書けない（ディレクトリ作成失敗等）場合も例外を
  外へ出さず、生成結果は通常どおり返る。トレースの失敗で相談を
  落とさない。
- trace_label が None のときはファイルを作らず、通常実行の
  振る舞いを変えない。
- ランナー側は _run_generation_phase が
  consultation-{id}-{phase}-round-{round_no}、
  _retry_final_generation が consultation-{id}-retry という
  trace_label を timed_post_chat へ渡す。
  ai_consultation._timed_post_chat / _post_chat は trace_label を
  受けて実体（ai_chat_client.post_chat）へ渡す。

既存テストとの両立（実装への期待として明記する）:
- 既存テストのフェイク（_timed_post_chat / _post_chat の差し替え）
  は trace_label 引数を受け取らないものが多い。ランナーと
  _timed_post_chat は、呼び先が trace_label を受け付けない場合
  （明示引数も **kwargs も無い場合）は trace_label を渡さず
  従来どおり呼び、TypeError で既存テストを壊さないこと。
  受け付ける場合（明示引数または **kwargs がある場合）は
  キーワード引数 trace_label として渡すこと。
  署名を見て渡し分ける等、既存フェイクを壊さない渡し方にする。

実ネットワーク・実時刻には依存しない（httpx はフェイクに差し替え、
トレース先は tmp_path、ファイル名の時刻は glob と数字の有無で
確認する）。
"""
import json
import re
import stat
import threading
import time

import httpx
import pytest

from app.core import ai_chat_client as chat
from app.core import ai_consultation as ac

CONN = {"endpoint": "https://ai.example.test/v1", "api_key": "test-key",
        "model": "fake-model-1", "timeout_seconds": 600}
MESSAGES = [{"role": "user", "content": "質問マーカー"}]
LABEL = "consultation-472-planning-round-1"


def _sse(payload):
    return "data: " + json.dumps(payload, ensure_ascii=False)


def _chunk(delta=None, finish_reason=None):
    return _sse({"choices": [{"index": 0, "delta": delta or {},
                              "finish_reason": finish_reason}]})


class _StreamResponse:
    """httpx のストリーミング応答のフェイク（#470 の流儀）。"""

    def __init__(self, lines=(), payload=None,
                 content_type="text/event-stream", block_event=None):
        self.status_code = 200
        self.headers = {"content-type": content_type}
        self._lines = list(lines)
        self._payload = payload
        self._block_event = block_event
        self.closed = False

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
        return b""

    def json(self):
        return self._payload

    def close(self):
        self.closed = True


class _FakeStreamClient:
    """httpx.Client のフェイク。stream() の応答を脚本で返す。"""

    def __init__(self, response):
        self.response = response
        self.requests = []
        self.closed = False

    def install(self, monkeypatch):
        fake = self

        class FakeClient:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def stream(self, method, url, json=None, headers=None, **k):
                fake.requests.append({"method": method, "url": url,
                                      "json": json})
                return fake.response

            def close(self):
                fake.closed = True

        monkeypatch.setattr(httpx, "Client", FakeClient)
        return fake


def _post(monkeypatch, fake, **kwargs):
    fake.install(monkeypatch)
    return chat.post_chat(CONN, MESSAGES, **kwargs)


def _trace_files(trace_dir, label=LABEL):
    return sorted(trace_dir.glob(f"*{label}*"))


def _only_trace_text(trace_dir, label=LABEL):
    files = _trace_files(trace_dir, label)
    assert len(files) == 1, f"トレースファイルが1件でない: {files}"
    return files[0], files[0].read_text(encoding="utf-8")


def _assert_headings(text):
    """本文と思考を見出しで区別できること。"""
    assert "reasoning_content" in text
    # reasoning_content の一部ではない単独の content 見出しがあること
    assert re.search(r"(?<![\w])content(?![\w])", text)


# ------------------------------------------------------------ ストリーム

def test_trace_stream_writes_header_and_fragments(monkeypatch, tmp_path):
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    lines = [
        _chunk({"role": "assistant",
                "reasoning_content": "THINK-FRAG-1"}),
        _chunk({"content": "BODY-FRAG-1"}),
        _chunk({"reasoning_content": "THINK-FRAG-2",
                "content": "BODY-FRAG-2"}),
        _chunk({"content": ""}),
        _chunk({"content": None, "reasoning_content": None}),
        _chunk({}, finish_reason="stop"),
        "data: [DONE]",
    ]
    fake = _FakeStreamClient(_StreamResponse(lines))
    body = _post(monkeypatch, fake, trace_label=LABEL)

    # 生成結果は通常どおり組み立てられる
    message = body["choices"][0]["message"]
    assert message["content"] == "BODY-FRAG-1BODY-FRAG-2"
    assert message["reasoning_content"] == "THINK-FRAG-1THINK-FRAG-2"

    path, text = _only_trace_text(trace_dir)
    # ファイル名にラベルと開始時刻（数字）を含む
    assert LABEL in path.name
    assert re.search(r"\d{4}", path.name), path.name
    # ヘッダにラベルと開始時刻（日付）を含む
    assert LABEL in text
    assert re.search(r"\d{4}-\d{2}-\d{2}", text)
    # 断片が見出し付きで、届いた順に残る
    _assert_headings(text)
    positions = [text.index(marker) for marker in (
        "THINK-FRAG-1", "BODY-FRAG-1", "THINK-FRAG-2", "BODY-FRAG-2")]
    assert positions == sorted(positions)


def test_trace_written_incrementally_before_stream_ends(
        monkeypatch, tmp_path):
    """生成の途中でも、届いた断片が flush されて読めること。

    停止（取消・強制終了）してもそこまで残るための前提。
    """
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    block = threading.Event()
    response = _StreamResponse(
        [_chunk({"reasoning_content": "THINK-EARLY"})],
        block_event=block)
    fake = _FakeStreamClient(response)
    fake.install(monkeypatch)
    result = {}

    def run():
        try:
            result["body"] = chat.post_chat(
                CONN, MESSAGES, trace_label=LABEL)
        except BaseException as e:  # noqa: BLE001 - 結果として記録する
            result["error"] = e

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 5
        text = ""
        while time.monotonic() < deadline:
            files = _trace_files(trace_dir)
            if files:
                text = files[0].read_text(encoding="utf-8")
                if "THINK-EARLY" in text:
                    break
            if "error" in result:
                break
            time.sleep(0.02)
        # ストリームが終わる前にヘッダと断片が読める
        assert LABEL in text
        assert "THINK-EARLY" in text
        assert worker.is_alive()
    finally:
        block.set()
        worker.join(timeout=5)
    assert not worker.is_alive()
    assert "error" not in result
    message = result["body"]["choices"][0]["message"]
    assert message["reasoning_content"] == "THINK-EARLY"


def test_trace_remains_when_stream_errors_midway(monkeypatch, tmp_path):
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    lines = [
        _chunk({"reasoning_content": "THINK-BEFORE-ERROR"}),
        _chunk({"content": "BODY-BEFORE-ERROR"}),
        _sse({"error": {"message": "upstream exploded mid-stream"}}),
    ]
    fake = _FakeStreamClient(_StreamResponse(lines))
    with pytest.raises(RuntimeError, match="upstream exploded"):
        _post(monkeypatch, fake, trace_label=LABEL)
    _path, text = _only_trace_text(trace_dir)
    assert "THINK-BEFORE-ERROR" in text
    assert "BODY-BEFORE-ERROR" in text


# ------------------------------------------------------------ JSON応答

def test_trace_json_body_writes_content_and_reasoning(
        monkeypatch, tmp_path):
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    payload = {"choices": [{"message": {
        "role": "assistant", "content": "BODY-JSON",
        "reasoning_content": "THINK-JSON"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2}}
    response = _StreamResponse(
        payload=payload, content_type="application/json; charset=utf-8")
    fake = _FakeStreamClient(response)
    body = _post(monkeypatch, fake, trace_label=LABEL)
    assert body == payload
    _path, text = _only_trace_text(trace_dir)
    assert LABEL in text
    _assert_headings(text)
    assert "THINK-JSON" in text
    assert "BODY-JSON" in text


def test_trace_json_body_without_reasoning(monkeypatch, tmp_path):
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    payload = {"choices": [{"message": {
        "role": "assistant", "content": "BODY-ONLY"}}]}
    response = _StreamResponse(
        payload=payload, content_type="application/json")
    fake = _FakeStreamClient(response)
    body = _post(monkeypatch, fake, trace_label=LABEL)
    assert body == payload
    _path, text = _only_trace_text(trace_dir)
    assert "BODY-ONLY" in text


# ------------------------------------------------------------ 置き場・失敗時

def test_trace_default_dir_is_debug_traces_under_cwd(
        monkeypatch, tmp_path):
    monkeypatch.delenv("AI_CONSULTATION_TRACE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    lines = [_chunk({"content": "BODY-DEFAULT-DIR"}), "data: [DONE]"]
    fake = _FakeStreamClient(_StreamResponse(lines))
    _post(monkeypatch, fake, trace_label=LABEL)
    _path, text = _only_trace_text(tmp_path / "debug-traces")
    assert "BODY-DEFAULT-DIR" in text


def test_no_trace_file_when_label_is_none(monkeypatch, tmp_path):
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    monkeypatch.chdir(tmp_path)
    lines = [_chunk({"reasoning_content": "THINK-NO-TRACE",
                     "content": "BODY-NO-TRACE"}),
             "data: [DONE]"]
    fake = _FakeStreamClient(_StreamResponse(lines))
    body = _post(monkeypatch, fake)
    assert body["choices"][0]["message"]["content"] == "BODY-NO-TRACE"
    assert not trace_dir.exists() or list(trace_dir.iterdir()) == []
    assert not (tmp_path / "debug-traces").exists()


def test_trace_dir_unwritable_does_not_break_generation(
        monkeypatch, tmp_path):
    """トレース先を作れなくても生成結果は通常どおり返る。"""
    blocker = tmp_path / "blocker"
    blocker.write_text("ファイルなので配下に作れない", encoding="utf-8")
    monkeypatch.setenv(
        "AI_CONSULTATION_TRACE_DIR", str(blocker / "traces"))
    lines = [_chunk({"reasoning_content": "THINK-UNWRITABLE",
                     "content": "BODY-UNWRITABLE"}),
             "data: [DONE]"]
    fake = _FakeStreamClient(_StreamResponse(lines))
    body = _post(monkeypatch, fake, trace_label=LABEL)
    message = body["choices"][0]["message"]
    assert message["content"] == "BODY-UNWRITABLE"
    assert message["reasoning_content"] == "THINK-UNWRITABLE"


def test_trace_dir_unwritable_json_body_still_returns(
        monkeypatch, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("ファイルなので配下に作れない", encoding="utf-8")
    monkeypatch.setenv(
        "AI_CONSULTATION_TRACE_DIR", str(blocker / "traces"))
    payload = {"choices": [{"message": {
        "role": "assistant", "content": "BODY-JSON-UNWRITABLE",
        "reasoning_content": "THINK-JSON-UNWRITABLE"}}]}
    response = _StreamResponse(
        payload=payload, content_type="application/json")
    fake = _FakeStreamClient(response)
    body = _post(monkeypatch, fake, trace_label=LABEL)
    assert body == payload


# ------------------------------------------------------------ ランナー配線

def _answer_body(content="回答マーカー"):
    return {"choices": [{"message": {"role": "assistant",
                                     "content": content}}]}


def _run_phase(monkeypatch, fake_timed, phase="planning",
               first_round_no=3, max_rounds=1, allowed_names=None):
    monkeypatch.setattr(ac, "_timed_post_chat", fake_timed)
    monkeypatch.setattr(ac, "emit_event", lambda name, **kw: None)
    monkeypatch.setattr(
        ac, "execute_tool",
        lambda name, arguments, consultation_id=None, phase=None:
        "ツール結果マーカー")
    return ac._run_generation_phase(
        CONN, list(MESSAGES), 472, time.monotonic() + 600,
        ac._new_stats(), 0, [0], tools=None,
        allowed_names=allowed_names, max_rounds=max_rounds,
        first_round_no=first_round_no, phase=phase)


def test_run_generation_phase_passes_trace_label(monkeypatch):
    seen = []

    def fake_timed(connection, messages, stats, tools=None, timeout=None,
                   is_cancelled=None, trace_label=None):
        seen.append(trace_label)
        if len(seen) == 1:
            return {"choices": [{"message": {
                "role": "assistant", "content": None,
                "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "calculate",
                                 "arguments": "{\"expression\": \"1+1\"}"},
                }]}}]}, 0.1
        return _answer_body(), 0.1

    answer, count, next_round = _run_phase(
        monkeypatch, fake_timed, max_rounds=2)
    assert answer == "回答マーカー"
    assert count == 1 and next_round == 5
    # ラウンドごとに consultation-{id}-{phase}-round-{round_no}
    assert seen == ["consultation-472-planning-round-3",
                    "consultation-472-planning-round-4"]


def test_run_generation_phase_passes_label_to_kwargs_fake(monkeypatch):
    seen = {}

    def fake_timed(connection, messages, stats, tools=None, timeout=None,
                   is_cancelled=None, **kwargs):
        seen.update(kwargs)
        return _answer_body(), 0.1

    answer, _count, _next = _run_phase(monkeypatch, fake_timed)
    assert answer == "回答マーカー"
    assert seen.get("trace_label") == "consultation-472-planning-round-3"


def test_run_generation_phase_keeps_old_fake_working(monkeypatch):
    """trace_label を受けない既存フェイクでも壊れないこと。"""

    def fake_timed(connection, messages, stats, tools=None, timeout=None,
                   is_cancelled=None):
        return _answer_body(), 0.1

    answer, _count, _next = _run_phase(monkeypatch, fake_timed)
    assert answer == "回答マーカー"


def _retry(monkeypatch, fake_timed):
    monkeypatch.setattr(ac, "_timed_post_chat", fake_timed)
    monkeypatch.setattr(ac, "emit_event", lambda name, **kw: None)
    return ac._retry_final_generation(
        CONN, list(MESSAGES), 472, time.monotonic() + 600,
        ac._new_stats(), 1, RuntimeError("元の失敗マーカー"))


def test_retry_final_generation_passes_trace_label(monkeypatch):
    seen = {}

    def fake_timed(connection, messages, stats, tools=None, timeout=None,
                   is_cancelled=None, trace_label=None):
        seen["trace_label"] = trace_label
        return _answer_body("再送回答マーカー"), 0.1

    answer, count = _retry(monkeypatch, fake_timed)
    assert answer == "再送回答マーカー" and count == 1
    assert seen["trace_label"] == "consultation-472-retry"


def test_retry_final_generation_keeps_old_fake_working(monkeypatch):
    """trace_label を受けない既存フェイクでも壊れないこと。"""

    def fake_timed(connection, messages, stats, tools=None, timeout=None,
                   is_cancelled=None):
        return _answer_body("再送回答マーカー"), 0.1

    answer, count = _retry(monkeypatch, fake_timed)
    assert answer == "再送回答マーカー" and count == 1


# ------------------------------------------------------------ ファサード配線

def test_timed_post_chat_passes_trace_label(monkeypatch):
    seen = {}

    def fake_post(connection, messages, tools=None, timeout=None,
                  is_cancelled=None, trace_label=None):
        seen["trace_label"] = trace_label
        return _answer_body()

    monkeypatch.setattr(ac, "_post_chat", fake_post)
    body, _elapsed = ac._timed_post_chat(
        CONN, MESSAGES, ac._new_stats(), trace_label=LABEL)
    assert seen["trace_label"] == LABEL
    assert ac._extract_answer(body) == "回答マーカー"


def test_timed_post_chat_without_label_passes_none(monkeypatch):
    seen = {}

    def fake_post(connection, messages, tools=None, timeout=None,
                  is_cancelled=None, trace_label=None):
        seen["trace_label"] = trace_label
        return _answer_body()

    monkeypatch.setattr(ac, "_post_chat", fake_post)
    ac._timed_post_chat(CONN, MESSAGES, ac._new_stats())
    assert seen["trace_label"] is None


def test_timed_post_chat_keeps_old_post_fake_working(monkeypatch):
    """trace_label を受けない既存の _post_chat フェイクでも壊れない。

    ランナーがラベルを渡すようになっても、_post_chat だけを
    差し替えた既存テスト（実 _timed_post_chat 経由）が
    TypeError にならないための契約。
    """

    def fake_post(connection, messages, tools=None, timeout=None,
                  is_cancelled=None):
        return _answer_body()

    monkeypatch.setattr(ac, "_post_chat", fake_post)
    body, _elapsed = ac._timed_post_chat(
        CONN, MESSAGES, ac._new_stats(), trace_label=LABEL)
    assert ac._extract_answer(body) == "回答マーカー"


def test_post_chat_facade_passes_trace_label_to_impl(monkeypatch):
    seen = {}

    def fake_impl(connection, messages, tools=None, timeout=None,
                  is_cancelled=None, trace_label=None):
        seen["trace_label"] = trace_label
        return _answer_body()

    monkeypatch.setattr(ac, "_post_chat_impl", fake_impl)
    body = ac._post_chat(CONN, MESSAGES, trace_label=LABEL)
    assert seen["trace_label"] == LABEL
    assert ac._extract_answer(body) == "回答マーカー"

    ac._post_chat(CONN, MESSAGES)
    assert seen["trace_label"] is None


# ------------------------------------------------- 孤立サロゲート・権限

def test_trace_lone_surrogate_stream_does_not_break_generation(
        monkeypatch, tmp_path):
    """孤立サロゲートの断片で生成を落とさず、後続も残すこと。"""
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    lines = [
        'data: {"choices": [{"index": 0, "delta": '
        '{"reasoning_content": "\\ud83dTHINK-SURROGATE"}, '
        '"finish_reason": null}]}',
        _chunk({"content": "BODY-AFTER-SURROGATE"}),
        _chunk({}, finish_reason="stop"),
        "data: [DONE]",
    ]
    fake = _FakeStreamClient(_StreamResponse(lines))
    body = _post(monkeypatch, fake, trace_label=LABEL)
    message = body["choices"][0]["message"]
    assert message["reasoning_content"] == (
        json.loads('"\\ud83d"') + "THINK-SURROGATE")
    assert message["content"] == "BODY-AFTER-SURROGATE"
    _path, text = _only_trace_text(trace_dir)
    assert r"\ud83d" in text
    assert "THINK-SURROGATE" in text
    assert "BODY-AFTER-SURROGATE" in text


def test_trace_lone_surrogate_json_body_does_not_break_generation(
        monkeypatch, tmp_path):
    """非ストリーミングJSON応答の孤立サロゲートでも落とさないこと。"""
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    payload = {"choices": [{"message": {
        "role": "assistant", "content": "BODY-JSON-AFTER-SURROGATE",
        "reasoning_content": (
            json.loads('"\\ud83d"') + "THINK-JSON-SURROGATE")}}]}
    response = _StreamResponse(
        payload=payload, content_type="application/json")
    fake = _FakeStreamClient(response)
    body = _post(monkeypatch, fake, trace_label=LABEL)
    assert body == payload
    _path, text = _only_trace_text(trace_dir)
    assert r"\ud83d" in text
    assert "THINK-JSON-SURROGATE" in text
    assert "BODY-JSON-AFTER-SURROGATE" in text


def test_trace_dir_and_file_are_owner_only(monkeypatch, tmp_path):
    """思考・本文が反響しうるため、所有者のみ読める権限にすること。"""
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("AI_CONSULTATION_TRACE_DIR", str(trace_dir))
    lines = [_chunk({"content": "BODY-OWNER-ONLY"}), "data: [DONE]"]
    fake = _FakeStreamClient(_StreamResponse(lines))
    _post(monkeypatch, fake, trace_label=LABEL)
    path, _text = _only_trace_text(trace_dir)
    assert stat.S_IMODE(trace_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
