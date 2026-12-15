"""Issue #472 続き: 計算フェーズの指示を絞る。

背景: 相談97の計算フェーズは約5分・生成3回で calculate は
2回だけ呼ばれ、大半は暗算・検算に時間を使っていた。

仕様（本テストで固定する文面の向き）:
1. フェーズ分離ONの計算フェーズの指示（前提＋今やる作業）に、
   次の3点が入ること。文言の完全一致は求めず、要素の
   組み合わせで判定する。
   - 暗算をしないこと（暗算禁止）。
   - 式を立てて calculate に渡すこと（式と calculate が
     同じ文にあり、立てる／渡す等の動詞を伴う）。
   - 結果を並べるだけにすること（結果を並べる／列挙する／
     示すことに「だけ」で絞る）。
2. 計算の一覧の形式や保存の扱いは変えない。既存の要点
   （収集結果から必要な計算を拾う／最終回答は書かない／
   計算できなかった理由・計算不要の理由を明示する）と、
   入力構成（前提＋今やる作業＋作業に必要な情報）は保つ。
   文面は長くしない（前提＋今やる作業の合計に緩い上限）。
3. フェーズ分離OFF側の最終フェーズ（calculate のみ）にも
   同じ向きのうち「暗算せず、式を立てて calculate に渡す」
   は効くため揃える。OFF側はその後に最終回答を書く段階
   なので、「結果を並べるだけ」は求めない。揃え方は実装
   判断とする（共通の calculate 案内を強める／最終フェーズ
   入口で指示を足す、のどちらでもよい）。本テストは最終
   フェーズの生成に実際に渡るメッセージ全体で判定する。

組み立て経路（既存）:
    - 計算フェーズ: ``build_phase_messages("calculating", ...)``
      の user 入力が「前提＋今やる作業＋作業に必要な情報」。
      要点はスキル等の情報側ではなく前提・作業側に入ること。
    - OFF側: ``run_consultation`` が system を
      ``BASE_INSTRUCTION + TOOL_CARD_GUIDANCE`` とし、
      ``_run_with_tools`` が通常フェーズの後に最終フェーズ
      （calculate のみ）へ移る。本テストはその組み立てを
      再現し、API呼び出しだけをフェイクに差し替える
      （test_ai_final_calculate_406.py の流儀）。通常ラウンド
      は calculate だけを返させ、実ネットワークを避ける。

Red の確認（想定）: 現行の計算フェーズ指示には「式」への
言及が無く、「結果を列挙してください」に「だけ」の絞りも
無いため、式・結果の2テストとOFF側の1テストが文面の
向きの不一致で失敗する。暗算禁止と既存要点の保持は現行
でも合格する回帰ガードである。セットアップ由来のエラー
では失敗しないこと。

いずれも DB は不要で、実ネットワーク・実時刻にも依存しない。
"""

import json
import re
import types

from app.core.ai_prompt import build_phase_messages

SKILL = "スキルマーカー"
CONTEXT = "文脈マーカー"
REQUEST = "要望マーカー"
COLLECTED = "収集マーカー"


def _calculating_user():
    msgs = build_phase_messages(
        "calculating", SKILL, CONTEXT, REQUEST, collected=COLLECTED)
    return msgs[1]["content"]


def _premise_and_task(user):
    """前提＋今やる作業（情報側のスキル等は含めない）。"""
    return user[:user.index("### 作業に必要な情報")]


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


# ------------------------------------------------- 1. 計算フェーズの向き

def test_calculating_instruction_forbids_mental_arithmetic():
    _assert_no_mental_arithmetic(_premise_and_task(_calculating_user()))


def test_calculating_instruction_hands_formula_to_calculate():
    _assert_formula_to_calculate(_premise_and_task(_calculating_user()))


def test_calculating_instruction_only_lists_results():
    # 「結果を並べるだけ」に絞ること。「結果を列挙してください」
    # のような絞りの無い列挙指示だけでは合格としない。
    text = _premise_and_task(_calculating_user())
    patterns = (
        r"結果[^。]{0,20}(並べ|列挙|示)[^。]{0,10}だけ",
        r"結果だけ[^。]{0,15}(並べ|列挙|示)",
        r"(並べ|列挙)[^。]{0,10}結果だけ",
    )
    assert any(re.search(p, text) for p in patterns), (
        "「結果を並べるだけにすること」旨の指示がありません: "
        f"{text!r}")


# ------------------------------------------- 2. 既存の要点・構成の保持

def test_calculating_instruction_keeps_existing_points_and_structure():
    user = _calculating_user()
    premise = user.index("### 前提")
    task = user.index("### 今やる作業")
    info = user.index("### 作業に必要な情報")
    assert premise < task < info
    text = _premise_and_task(user)
    # 収集結果から必要な計算を拾うこと
    assert "収集結果" in text and "calculate" in text
    # 最終回答は書かないこと
    assert re.search(r"最終回答[^。]{0,15}書かない", text), text
    # 計算できなかった理由・計算不要の理由を明示すること
    assert "理由" in text and "明示" in text, text
    # 文面を長くしないこと（現行の前提＋作業は約330字。
    # 要点を足しても1.5倍程度に収まる緩い上限とする）
    assert len(text) <= 500, (
        f"計算フェーズの指示が長くなっています: {len(text)}字")


# --------------------------------- 3. OFF側の最終フェーズにも揃える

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
    """OFF側の最終フェーズ（calculate のみ）の生成に渡る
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
