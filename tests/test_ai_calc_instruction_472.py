"""Issue #472 続き: 最終フェーズの calculate 指示。

背景: 計算の場面でモデルが暗算・検算に時間を使っていた。
最終フェーズ（calculate のみ）の生成に実際に渡るメッセージに、
「暗算せず、式を立てて calculate に渡す」旨が入ることを固定
する。文言の完全一致は求めず、要素の組み合わせで判定する。

組み立て経路（既存）: ``run_consultation`` が system を
``BASE_INSTRUCTION + TOOL_CARD_GUIDANCE`` とし、
``_run_with_tools`` が通常フェーズの後に最終フェーズ
（calculate のみ）へ移る。本テストはその組み立てを再現し、
API呼び出しだけをフェイクに差し替える。通常ラウンドは
calculate だけを返させ、実ネットワークを避ける。

DB は不要で、実ネットワーク・実時刻にも依存しない。
"""

import json
import re
import types

SKILL = "スキルマーカー"
CONTEXT = "文脈マーカー"
REQUEST = "要望マーカー"


def _sentences(text):
    return [s for s in re.split(r"[。\n]", text) if s.strip()]


def _assert_no_mental_arithmetic(text):
    # 「暗算しない／暗算せず／暗算に頼らない」等の禁止が入ること。
    # 「暗算や筆算の過程を書かない」だけでは、書かずに暗算する
    # 余地が残るため、それ単独では合格としない。
    pattern = (
        r"暗算[^。]{0,15}(しない|せず|禁止|頼ら|行わない|やらない)"
        r"|(しない|せず)[^。]{0,15}暗算")
    assert re.search(pattern, text), (
        "「暗算しない」旨の指示がありません: "
        f"{text!r}")


def _assert_formula_to_calculate(text):
    # 式（数式・計算式を含む）と calculate が同じ文にあり、
    # 立てる／作る／渡す／送る等の動詞を伴うこと。
    for sentence in _sentences(text):
        if "calculate" not in sentence:
            continue
        if not re.search(r"(数式|計算式|式)", sentence):
            continue
        if re.search(r"(立て|組み立て|作っ|作り|渡|送|入力|指定)",
                     sentence):
            return
    raise AssertionError(
        "「式を立てて calculate に渡す」旨の指示がありません: "
        f"{text!r}")


# --------------------------------- 最終フェーズの指示

def _answer_payload(text):
    return {"choices": [{"message": {"role": "assistant",
                                     "content": text}}]}


def _calculate_payload(call_id):
    return {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": "calculate",
                         "arguments": json.dumps(
                             {"expression": "1+1"})},
        }],
    }}]}


def test_final_phase_messages_carry_formula_instruction(monkeypatch):
    """最終フェーズ（calculate のみ）の生成に渡る
    メッセージに、暗算禁止と「式を立てて calculate に渡す」
    が入ること（共通案内の強化でも、最終フェーズ入口での
    指示追加でもよい）。"""
    import app.core.ai_consultation as mod
    import app.core.ai_tools as ai_tools

    monkeypatch.setattr(
        mod, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    monkeypatch.setattr(mod, "emit_event", lambda name, **kw: None)
    monkeypatch.setattr(ai_tools, "emit_event", lambda name, **kw: None)

    calls = []

    def fake_timed(connection, messages, stats, tools=None,
                   timeout=None, is_cancelled=None):
        calls.append({"tools": tools, "messages": list(messages)})
        if len(calls) <= 10:
            # 通常ラウンド（全ツール）では calculate だけを返す
            return _calculate_payload(f"call_{len(calls)}"), 0.1
        return _answer_payload("## 結論\n\n回答です。\n"), 0.1

    monkeypatch.setattr(mod, "_timed_post_chat", fake_timed)

    # run_consultation の組み立てを再現する:
    # system = BASE_INSTRUCTION + TOOL_CARD_GUIDANCE
    messages = mod.build_messages(SKILL, CONTEXT, REQUEST)
    messages[0]["content"] = (
        mod.BASE_INSTRUCTION + mod.TOOL_CARD_GUIDANCE)
    connection = {
        "endpoint": "https://ai.example.test/v1",
        "api_key": "test-only-key-472",
        "model": "fake-model-1",
        "timeout_seconds": 600,
    }
    answer, _count = mod._run_with_tools(
        connection, messages, 472, 1000.0, [0], mod._new_stats())
    assert "結論" in answer
    assert len(calls) == 11, len(calls)

    final_call = calls[10]
    tool_names = [(t.get("function") or {}).get("name")
                  for t in final_call["tools"] or []]
    assert tool_names == ["calculate"], tool_names
    final_text = "\n".join(
        str(m.get("content") or "")
        for m in final_call["messages"] if isinstance(m, dict))
    _assert_no_mental_arithmetic(final_text)
    _assert_formula_to_calculate(final_text)
