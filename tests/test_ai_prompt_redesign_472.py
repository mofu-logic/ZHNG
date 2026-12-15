"""Issue #472 第1段: フェーズ別system・文脈新調・収集結果の保存。"""
import json
import types

PLAN = "計画マーカー"
COLLECT = "収集マーカー 配当40円"
CALC = "計算マーカー"
ANSWER = "回答マーカー"


def _payload(text):
    return {"choices": [{"message": {"role": "assistant",
                                     "content": text}}]}


def _tool(name, args):
    return {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": name, "arguments": json.dumps(args)}}]}}]}


def _text(messages):
    return "\n".join(str(m.get("content") or "") for m in messages)


def _run(monkeypatch):
    import app.core.ai_consultation as mod
    monkeypatch.setattr(
        mod, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    monkeypatch.setattr(mod, "emit_event", lambda *a, **k: None)
    calls = []
    collected = []

    def responder(n):
        return [_payload(PLAN), _payload(COLLECT),
                _tool("calculate", {"expression": "40/1000*100"}),
                _payload(CALC), _payload(ANSWER)][n - 1]

    def fake(connection, messages, stats, tools=None, timeout=None,
             is_cancelled=None):
        calls.append(list(messages))
        return responder(len(calls)), 0.1

    monkeypatch.setattr(mod, "_timed_post_chat", fake)
    answer, _ = mod._run_with_tools(
        {"endpoint": "https://ai.example.test/v1", "model": "m",
         "timeout_seconds": 600},
        [], 472, 1000.0, [0], mod._new_stats(), phased=True,
        tools_enabled=True, on_collected=collected.append,
        inputs={"skill_markdown": "スキルマーカー",
                "context": "文脈マーカー",
                "request": "要望マーカー"})
    return calls, collected, answer


def test_phase_systems_and_fresh_context(monkeypatch):
    calls, collected, answer = _run(monkeypatch)
    assert answer == ANSWER
    systems = [c[0]["content"] for c in calls]
    # system は全フェーズ共通の基本姿勢だけ（Issue #472 続き）
    assert len(set(systems)) == 1
    assert "web_fetch" not in systems[0]
    assert "calculate" not in systems[0]
    # ツール案内は使うフェーズの「今やる作業」に置く
    assert "web_fetch" not in _text(calls[0])
    assert "web_fetch" in _text(calls[1])
    assert "calculate" in _text(calls[2])
    assert "web_fetch" not in _text(calls[2])
    # 執筆の前提: 執筆した結果をもとに追加の要望への見解
    assert "執筆した結果をもとに、追加の要望への見解" in _text(calls[4])
    # 文脈新調: 収集に要望なし、計算に文脈・要望なし
    assert "要望マーカー" in _text(calls[0])
    assert "要望マーカー" not in _text(calls[1])
    assert PLAN in _text(calls[1])
    assert "文脈マーカー" not in _text(calls[2])
    assert "要望マーカー" not in _text(calls[2])
    assert COLLECT in _text(calls[2])
    # 執筆: 計画・収集・計算・要望が揃う。前フェーズの会話履歴はない
    write = _text(calls[4])
    for marker in (PLAN, COLLECT, "40/1000*100", "要望マーカー",
                   "スキルマーカー", "文脈マーカー"):
        assert marker in write
    assert all(m["role"] != "assistant" for m in calls[4])
    assert collected == [COLLECT]


def test_bridge_wording():
    from app.core.ai_prompt import REQUEST_BRIDGE, build_messages
    assert "結果をもとに" in REQUEST_BRIDGE
    assert "重点的に扱" not in REQUEST_BRIDGE
    msgs = build_messages("スキル", "文脈", "要望")
    assert "結果をもとに" in _text(msgs)


def test_plan_goal_includes_request():
    from app.core.ai_prompt import PLAN_INSTRUCTION
    assert "要望に答え" in PLAN_INSTRUCTION
