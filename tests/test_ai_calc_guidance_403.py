"""Issue #403: AI相談のツール有効時ガイダンスに calculate の
使用を明示する文を追加する。

仕様（Issue #403）:
1. ツール有効時の送信プロンプト（system）に、次の趣旨の
   ガイダンスが含まれること。
   「数値の計算は必ず calculate ツールで行うこと。計算ミスを
   防ぐため、回答の中で暗算や筆算の過程を書かないこと。」
   文言は既存ガイダンスの文体に合わせ調整可だが、意味は
   変えない（数値の計算は必ず calculate で行う／回答の中で
   暗算や筆算の過程を書かない）。
2. ツール無効時は上記ガイダンスが含まれず、プロンプト・
   ツール送信とも従来とバイト単位で同一であること。

組み立て経路の契約（既存、#379／#395／#401）:
    - ツール無効時: ``build_messages`` の system は
      ``BASE_INSTRUCTION`` そのもの。
    - ツール有効時: ``run_consultation`` が system を
      ``BASE_INSTRUCTION + TOOL_CARD_GUIDANCE`` に差し替える。
      よって新しいガイダンスは ``BASE_INSTRUCTION`` 自体には
      入れず、ガイダンス側（``TOOL_CARD_GUIDANCE``）に置く。

既存テストとの関係:
    - #401 の ``test_tools_disabled_prompt_is_byte_identical_to_
      base_instruction`` が、OFF 時に system が
      ``BASE_INSTRUCTION`` そのもので calculate への言及が無い
      ことを既に担保している。本ファイルの OFF 側テストは重複を
      避け、新ガイダンス固有の要素（「必ず calculate」「筆算」
      「過程を書かない」）が OFF 側に混ざらないことだけを追加で
      固定する。
    - #401 の有効時テストは「計算は calculate を使う」旨の
      弱い促し（現行文「計算が必要なときは、暗算に頼らず
      calculate ツールを使って計算してください」）で合格する
      ため、#403 の強い指示（必ず／過程を書かない）は本ファイル
      で新たに定義する。

いずれも定数と ``build_messages`` だけを見るため DB は不要で、
実ネットワーク・実時刻にも依存しない。

Red の確認（想定）: 現行の ``TOOL_CARD_GUIDANCE`` には「必ず」
「筆算」「過程を書かない」が無いため、有効時の2テストは
ガイダンス不在で失敗する。OFF 側の1テストは現行でも合格する
（従来どおりであることの回帰防止）。セットアップ由来の
エラーでは失敗しないこと。
"""

import re

from app.core import ai_consultation as ac

SKILL = "# 分析手順\nスキル本文のマーカーです。"
CONTEXT = "## 銘柄の事実\n文脈のマーカーです。"
REQUEST = "配当利回りを計算してください"


def _tools_enabled_system():
    # 有効時の組み立て経路（run_consultation）:
    # system = BASE_INSTRUCTION + TOOL_CARD_GUIDANCE
    return ac.BASE_INSTRUCTION + ac.TOOL_CARD_GUIDANCE


def test_tools_enabled_system_mandates_calculate_for_numeric_calculation():
    # 「数値の計算は必ず calculate ツールで行う」旨が、ツール
    # 有効時の system（ガイダンス側）に含まれること。
    # 文体の調整（「行うこと」→「行ってください」等や語順の
    # 入れ替え）を許容するため、要素の組み合わせで判定する。
    guidance = ac.TOOL_CARD_GUIDANCE
    system = _tools_enabled_system()
    assert "数値" in guidance and "計算" in guidance, (
        "ツール有効時ガイダンスに数値の計算への言及がありません: "
        f"{guidance!r}")
    mandatory = (
        re.search(r"必ず.{0,30}calculate", guidance)
        or re.search(r"calculate.{0,30}必ず", guidance))
    assert mandatory, (
        "「数値の計算は必ず calculate ツールで行う」旨の"
        "ガイダンスがありません（「必ず」と calculate の"
        f"組み合わせが含まれません）: {guidance!r}")
    # ガイダンスはベース指示より後（ガイダンス側）にあること。
    assert system.index("calculate") >= len(ac.BASE_INSTRUCTION)


def test_tools_enabled_system_forbids_writing_calculation_process():
    # 「計算ミスを防ぐため、回答の中で暗算や筆算の過程を
    # 書かない」旨が、ツール有効時のガイダンスに含まれること。
    guidance = ac.TOOL_CARD_GUIDANCE
    assert "暗算" in guidance and "筆算" in guidance, (
        "ツール有効時ガイダンスに暗算・筆算への言及が"
        f"ありません: {guidance!r}")
    assert re.search(r"過程.{0,10}書かない", guidance), (
        "「暗算や筆算の過程を書かない」旨のガイダンスが"
        f"ありません: {guidance!r}")
    assert re.search(r"回答.{0,30}(暗算|筆算|過程)", guidance), (
        "過程を書かない対象が回答の中である旨のガイダンスが"
        f"ありません: {guidance!r}")
    assert any(p in guidance for p in (
        "計算ミス", "計算の誤り", "計算の間違い", "計算誤り")), (
        "計算ミスを防ぐ旨のガイダンスがありません: "
        f"{guidance!r}")


def test_tools_disabled_prompt_has_no_new_calculate_guidance():
    # OFF 時は従来どおり: system は BASE_INSTRUCTION そのもので、
    # 新ガイダンスの要素はベース指示にも user 側にも混ざらない。
    # （calculate への言及自体が無いことは #401 のテストが担保）
    messages = ac.build_messages(SKILL, CONTEXT, REQUEST)
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == ac.BASE_INSTRUCTION
    for text in (ac.BASE_INSTRUCTION, messages[1]["content"]):
        assert "筆算" not in text
        assert not re.search(r"必ず.{0,30}calculate", text)
        assert not re.search(r"過程.{0,10}書かない", text)
