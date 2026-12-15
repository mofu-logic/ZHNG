"""Issue #466: 計画フェーズのプロンプト見直し。

固定する契約:
1. 計画フェーズの system は共通の基本姿勢だけで、ツール案内
   （web_fetch・read_result・calculate 等）と最終回答の指示
   （暫定判断か判断不能かを述べて回答を終える旨）を含まない。
2. 計画指示に項目数と分量の上限が入る。
3. ツール案内は使うフェーズの「今やる作業」に置く。
"""

import types

import pytest

ENDPOINT = "https://ai.example.test/v1"
MODEL = "fake-model-1"
ORIGINAL_SYSTEM = (
    "指示マーカー 暫定判断か判断不能かを述べて回答を終えること。"
    "web_fetch read_result calculate get_jgb_10y_yield "
    "get_edinet_financial_series"
)
PLAN_TEXT = "調べること: 配当。計算すること: 利回り。ゴール: 判断材料"
COLLECT_TEXT = "収集マーカー"
ANSWER_TEXT = "執筆マーカー"


def _answer_payload(text):
    return {"choices": [{"message": {"role": "assistant",
                                     "content": text}}]}


def _system_of(messages):
    return next(m["content"] for m in messages if m["role"] == "system")


def _text_of(messages):
    return "\n".join(str(m.get("content") or "") for m in messages)


@pytest.fixture()
def run_phased(monkeypatch):
    import app.core.ai_consultation as mod
    import app.core.ai_tools as ai_tools

    monkeypatch.setattr(
        mod, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    monkeypatch.setattr(mod, "emit_event", lambda name, **kw: None)
    monkeypatch.setattr(
        ai_tools, "emit_event", lambda name, **kw: None)

    def _run(*, tools_enabled=True):
        calls = []
        answers = [PLAN_TEXT, COLLECT_TEXT, "計算マーカー", ANSWER_TEXT]

        def fake_timed(connection, messages, stats, tools=None,
                       timeout=None, is_cancelled=None):
            calls.append({"tools": tools, "messages": list(messages)})
            return _answer_payload(answers[len(calls) - 1]), 0.1

        monkeypatch.setattr(mod, "_timed_post_chat", fake_timed)
        connection = {
            "endpoint": ENDPOINT, "api_key": "test-only-key-466",
            "model": MODEL, "timeout_seconds": 600,
        }
        answer, _count = mod._run_with_tools(
            connection, [], 466, 1000.0, [0], mod._new_stats(),
            phased=True, tools_enabled=tools_enabled,
            inputs={"skill_markdown": "スキルマーカー",
                    "context": "文脈マーカー", "request": ""})
        return types.SimpleNamespace(calls=calls, answer=answer)

    return _run


@pytest.mark.parametrize("tools_enabled", [True, False])
def test_plan_phase_system_is_plan_only(run_phased, tools_enabled):
    run = run_phased(tools_enabled=tools_enabled)
    assert run.answer == ANSWER_TEXT
    plan_system = _system_of(run.calls[0]["messages"])
    # 元の system（プロンプト＋ツール案内）は計画フェーズに残らない
    assert "指示マーカー" not in plan_system
    for forbidden in ("暫定判断", "判断不能", "web_fetch",
                      "read_result", "calculate", "get_jgb_10y_yield",
                      "get_edinet_financial_series"):
        assert forbidden not in plan_system, forbidden
    # system は共通の基本姿勢だけ。計画の前提は user 側にある
    assert "今は計画の段階です" in _text_of(run.calls[0]["messages"])


def test_plan_instruction_has_item_and_volume_limits(run_phased):
    run = run_phased()
    plan_req = _text_of(run.calls[0]["messages"])
    assert "調べること" in plan_req
    assert "計算すること" in plan_req
    assert "ゴール" in plan_req
    # 項目数の上限（調べる・計算する・ゴールの各区分）
    assert "最大8件" in plan_req
    assert "最大5件" in plan_req
    # 分量の上限（1項目と全体）
    assert "60字以内" in plan_req
    assert "1,000字以内" in plan_req


def test_system_restored_after_plan_phase(run_phased):
    # Issue #472 続き: system は共通、ツール案内は作業側に置く
    run = run_phased()
    assert len(run.calls) == 4
    systems = [_system_of(c["messages"]) for c in run.calls]
    assert len(set(systems)) == 1
    assert "web_fetch" in _text_of(run.calls[1]["messages"])
    assert "calculate" in _text_of(run.calls[2]["messages"])
    assert "追加の要望" in _text_of(run.calls[3]["messages"])


def test_plan_phase_without_system_message(monkeypatch):
    """system が無い入力でも計画専用 system を先頭に足して実行する。"""
    import app.core.ai_consultation as mod
    import app.core.ai_tools as ai_tools

    monkeypatch.setattr(
        mod, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    monkeypatch.setattr(mod, "emit_event", lambda name, **kw: None)
    monkeypatch.setattr(
        ai_tools, "emit_event", lambda name, **kw: None)
    calls = []
    answers = [PLAN_TEXT, COLLECT_TEXT, "計算マーカー", ANSWER_TEXT]

    def fake_timed(connection, messages, stats, tools=None, timeout=None, is_cancelled=None):
        calls.append(list(messages))
        return _answer_payload(answers[len(calls) - 1]), 0.1

    monkeypatch.setattr(mod, "_timed_post_chat", fake_timed)
    connection = {
        "endpoint": ENDPOINT, "api_key": "test-only-key-466",
        "model": MODEL, "timeout_seconds": 600,
    }
    answer, _count = mod._run_with_tools(
        connection, [], 466, 1000.0, [0], mod._new_stats(),
        phased=True, tools_enabled=True,
        inputs={"skill_markdown": "", "context": "文脈マーカー",
                "request": ""})
    assert answer == ANSWER_TEXT
    assert calls[0][0]["role"] == "system"
    assert "今は計画の段階です" in _text_of(calls[0])
    # 各フェーズに共通 system が付く（Issue #472 続き）
    assert all(c[0]["role"] == "system" for c in calls)
