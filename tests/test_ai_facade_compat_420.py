"""Issue #420 分割後のファサード互換の回帰テスト（PR #422 レビュー R1）。

分割前の ai_consultation / ai_tools 経由で使えた名前・旧来の呼び方・
差し替え境界（emit_event、往復上限や検索上限などの定数）が、分割後も
従来どおり効くことを固定する。将来のテストが「静かに効かない差し替え」
を書く事故を防ぐためのもの。
"""
import pytest

from app.core import ai_consultation as ac
from app.core import ai_tools as at

# 分割前（main 87b8042）にファサード経由で参照できたが、分割直後に
# 欠落していた名前（レビュー R1-a）。
AC_MISSING_NAMES = [
    "TOOL_DEFINITIONS", "CALCULATE_TOOL_DEFINITIONS",
    "DEFAULT_TIMEOUT_SECONDS", "_FinalRetryNeeded", "_emit_final_retry",
    "_emit_unparseable_round", "_execute_tool_calls", "_format_kind",
    "_healed_assistant_message", "_parse_text_tool_calls_or_raise",
    "_raise_if_disallowed_tool_calls", "_remaining_or_raise",
    "_retry_final_generation", "_run_generation_phase", "httpx", "json",
    "parse_skill_frontmatter", "parse_text_tool_calls",
    "request_template_out",
]
AT_MISSING_NAMES = [
    "_to_int", "evaluate_expression", "format_chunk", "get_result", "re",
]


def test_facade_names_restored():
    for name in AC_MISSING_NAMES:
        assert hasattr(ac, name), f"ai_consultation.{name} が無い"
    for name in AT_MISSING_NAMES:
        assert hasattr(at, name), f"ai_tools.{name} が無い"


def test_emit_round_old_style_call_uses_patched_emit_event(monkeypatch):
    events = []
    monkeypatch.setattr(ac, "emit_event",
                        lambda name, **kw: events.append((name, kw)))
    stats = {}
    ac._emit_round(1, 2, "structured", 0, "本文", 0.5, stats)
    assert stats["rounds"] == 2
    assert events[0][0] == "ai_consultation.round"


def test_emit_final_retry_old_style_call(monkeypatch):
    events = []
    monkeypatch.setattr(ac, "emit_event",
                        lambda name, **kw: events.append(name))
    ac._emit_final_retry(1, True)
    assert events == ["ai_consultation.final_retry"]


def test_emit_unparseable_round_old_style_call(monkeypatch):
    events = []
    monkeypatch.setattr(ac, "emit_event",
                        lambda name, **kw: events.append((name, kw)))
    ac._emit_unparseable_round(1, 3, "x", 0.1, {})
    assert events[0][1]["tool_calls_count"] == -1


def test_remaining_or_raise_old_style_call():
    assert ac._remaining_or_raise(ac.time.monotonic() + 60) > 0
    with pytest.raises(RuntimeError):
        ac._remaining_or_raise(ac.time.monotonic() - 1)


def test_parse_text_tool_calls_or_raise_old_style_call(monkeypatch):
    events = []
    monkeypatch.setattr(ac, "emit_event",
                        lambda name, **kw: events.append(name))
    assert ac._parse_text_tool_calls_or_raise("通常の回答です") is None
    with pytest.raises(RuntimeError):
        ac._parse_text_tool_calls_or_raise(
            "<tool_call>{壊れたJSON</tool_call>", 1, 1)
    assert events == ["ai_consultation.unparseable"]


def test_execute_tool_calls_old_style_call_uses_patched_execute_tool(
        monkeypatch):
    monkeypatch.setattr(
        ac, "execute_tool",
        lambda name, args, consultation_id=None, phase=None: "結果")
    current = []
    count = ac._execute_tool_calls(
        current,
        [{"id": "c1", "function": {"name": "calculate",
                                   "arguments": "{}"}}],
        1, 0)
    assert count == 1
    assert current[0]["content"] == "結果"


def test_run_generation_phase_old_style_call(monkeypatch):
    monkeypatch.setattr(ac, "emit_event", lambda name, **kw: None)
    monkeypatch.setattr(
        ac, "_timed_post_chat",
        lambda conn, msgs, stats, tools=None, timeout=None, is_cancelled=None: (
            {"choices": [{"message": {"content": "回答"}}]}, 0.1))
    answer, count, round_no = ac._run_generation_phase(
        {"timeout_seconds": 600}, [], 1,
        ac.time.monotonic() + 60, {}, 0, None,
        tools=None, allowed_names=None, max_rounds=1, first_round_no=1,
        phase="normal")
    assert (answer, count, round_no) == ("回答", 0, 2)


def test_retry_final_generation_old_style_call(monkeypatch):
    events = []
    monkeypatch.setattr(ac, "emit_event",
                        lambda name, **kw: events.append(name))
    monkeypatch.setattr(
        ac, "_timed_post_chat",
        lambda conn, msgs, stats, tools=None, timeout=None, is_cancelled=None: (
            {"choices": [{"message": {"content": "再送回答"}}]}, 0.1))
    answer, count = ac._retry_final_generation(
        {"timeout_seconds": 600}, [], 1, ac.time.monotonic() + 60,
        {}, 3, RuntimeError("元の失敗"))
    assert (answer, count) == ("再送回答", 3)
    assert events == ["ai_consultation.final_retry"]


def test_patched_max_tool_rounds_limits_run_with_tools(monkeypatch):
    """ac.MAX_TOOL_ROUNDS の差し替えが実行ループに効く（R1-d）。"""
    monkeypatch.setattr(ac, "MAX_TOOL_ROUNDS", 1)
    monkeypatch.setattr(ac, "MAX_FINAL_CALCULATE_ROUNDS", 1)
    monkeypatch.setattr(ac, "emit_event", lambda name, **kw: None)
    monkeypatch.setattr(
        ac, "execute_tool",
        lambda name, args, consultation_id=None, phase=None: "結果")
    calls = {"n": 0}

    def fake_timed_post_chat(conn, msgs, stats, tools=None, timeout=None, is_cancelled=None):
        calls["n"] += 1
        if tools:
            body = {"choices": [{"message": {
                "content": None,
                "tool_calls": [{"id": "c1", "function": {
                    "name": "calculate", "arguments": "{}"}}]}}]}
        else:
            body = {"choices": [{"message": {"content": "確定回答"}}]}
        return body, 0.1

    monkeypatch.setattr(ac, "_timed_post_chat", fake_timed_post_chat)
    answer, count = ac._run_with_tools(
        {"timeout_seconds": 600}, [{"role": "user", "content": "q"}],
        1, ac.time.monotonic(), [0], {})
    # 通常1回＋最終1回で上限に達し、ツールなし確定生成で終わる
    assert answer == "確定回答"
    assert count == 2
    assert calls["n"] == 3


class _FakeDDGS:
    results = [{"title": f"t{i}", "href": f"https://example.com/{i}",
                "body": "b"} for i in range(5)]

    def __init__(self, timeout=None):
        self.timeout = timeout

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def text(self, query, max_results=None, region=None):
        return self.results[:max_results]


def test_web_search_impl_old_style_call_uses_patched_ddgs(monkeypatch):
    monkeypatch.setattr(at, "DDGS", _FakeDDGS)
    out = at._web_search_impl("検索語")
    assert "t0" in out


def test_patched_max_search_results(monkeypatch):
    """at.MAX_SEARCH_RESULTS の差し替えが検索・整形に効く（R1-d）。"""
    monkeypatch.setattr(at, "DDGS", _FakeDDGS)
    monkeypatch.setattr(at, "MAX_SEARCH_RESULTS", 2)
    out = at.web_search("検索語")
    assert "t1" in out and "t2" not in out
    formatted = at._format_search_results(_FakeDDGS.results)
    assert "t1" in formatted and "t2" not in formatted


def test_patched_search_attempts_and_delay(monkeypatch):
    """SEARCH_MAX_ATTEMPTS / SEARCH_RETRY_DELAY_SECONDS の差し替え。"""
    attempts = {"n": 0}

    class FlakyDDGS(_FakeDDGS):
        def text(self, query, max_results=None, region=None):
            attempts["n"] += 1
            raise RuntimeError("検索失敗")

    monkeypatch.setattr(at, "DDGS", FlakyDDGS)
    monkeypatch.setattr(at, "SEARCH_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(at, "SEARCH_RETRY_DELAY_SECONDS", 0)
    with pytest.raises(RuntimeError):
        at.web_search("検索語")
    assert attempts["n"] == 3


def test_direct_runners_use_patched_emit_event(monkeypatch):
    """_run_calculate 等の直接呼び出しでも差し替えが効く（R1-c）。"""
    events = []
    monkeypatch.setattr(at, "emit_event",
                        lambda name, **kw: events.append(name))
    assert at._run_calculate({"expression": "1+1"}, 1) == "2"
    out = at._run_read_result({"result_id": "x"}, 1)
    assert "エラー" in out
    assert at._run_tool("calculate", "expression", "1+1",
                        lambda v: "2", 1) == "2"
    assert events == ["ai_tool.calculate", "ai_tool.read_result",
                      "ai_tool.calculate"]
