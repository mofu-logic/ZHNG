"""Issue #466 の計画プロンプト見直しは、Issue #472「計画フェーズを
抜く」で置き換えられた。ここでは計画が無くなった後の契約を固定する:

1. フェーズ分離ONは収集から始まる。最初の生成に計画の指示
   （調べること・計算すること・ゴールの列挙と項目数・分量の
   上限）は含まれない。
2. 各フェーズの system は共通の基本姿勢だけで、ツール案内
   （web_fetch・read_result・calculate 等）と最終回答の指示
   （暫定判断か判断不能かを述べて回答を終える旨）を含まない。
3. ツール案内は使うフェーズの「今やる作業」に置く。
"""

import types

import pytest

ENDPOINT = "https://ai.example.test/v1"
MODEL = "fake-model-1"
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
        answers = [COLLECT_TEXT, "計算マーカー", ANSWER_TEXT]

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
def test_first_phase_is_collecting_with_common_system(
        run_phased, tools_enabled):
    run = run_phased(tools_enabled=tools_enabled)
    assert run.answer == ANSWER_TEXT
    assert len(run.calls) == 3
    first_system = _system_of(run.calls[0]["messages"])
    for forbidden in ("暫定判断", "判断不能", "web_fetch",
                      "read_result", "calculate", "get_jgb_10y_yield",
                      "get_edinet_financial_series"):
        assert forbidden not in first_system, forbidden
    # 最初から収集の段階で、計画の段階は無い
    first_text = _text_of(run.calls[0]["messages"])
    assert "今は収集の段階です" in first_text
    assert "計画" not in first_text


def test_no_plan_instruction_in_any_phase(run_phased):
    run = run_phased()
    for call in run.calls:
        text = _text_of(call["messages"])
        assert "計画だけを列挙" not in text
        assert "調べること（最大8件）" not in text
        assert "計算すること（最大8件）" not in text
        assert "ゴールとする条件" not in text
        assert "計画" not in text


def test_system_common_and_guidance_in_task(run_phased):
    run = run_phased()
    assert len(run.calls) == 3
    systems = [_system_of(c["messages"]) for c in run.calls]
    assert len(set(systems)) == 1
    assert "web_fetch" in _text_of(run.calls[0]["messages"])
    assert "calculate" in _text_of(run.calls[1]["messages"])
    assert "追加の要望" in _text_of(run.calls[2]["messages"])


def test_phases_without_system_message(monkeypatch):
    """system が無い入力でも共通 system を先頭に足して実行する。"""
    import app.core.ai_consultation as mod
    import app.core.ai_tools as ai_tools

    monkeypatch.setattr(
        mod, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    monkeypatch.setattr(mod, "emit_event", lambda name, **kw: None)
    monkeypatch.setattr(
        ai_tools, "emit_event", lambda name, **kw: None)
    calls = []
    answers = [COLLECT_TEXT, "計算マーカー", ANSWER_TEXT]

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
    assert len(calls) == 3
    assert "今は収集の段階です" in _text_of(calls[0])
    # 各フェーズに共通 system が付く（Issue #472 続き）
    assert all(c[0]["role"] == "system" for c in calls)
