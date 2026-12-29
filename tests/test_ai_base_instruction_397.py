"""Issue #397: AI相談のベース指示に「収束の許可と不足の明示」を追加する。

仕様（Issue #397、2026-12-10 確定）:
    AI相談のアプリ固定のベース指示
    （``app.core.ai_consultation.BASE_INSTRUCTION``）に、次の趣旨の
    文言を追加する。変更は文言の追加のみで、プロンプトの組み立て
    順序・他の振る舞いは変更しない。

    - 必要な情報が不足し、取得を試みても得られない場合は、その旨と
      不足している情報を明示すること
    - その上で、手元の情報で言える範囲の暫定判断か、判断不能かを
      述べて回答を終えること
    - 中途半端な推測で断定しないこと
    - ツールの有効・無効を問わず適用される一般原則としてベース指示
      に置くこと

検証の粒度:
    最終文言は実装工程で確定するため、本ファイルでは文言の完全一致
    は求めず、仕様の構成要素であるキーフレーズ（同義の言い換えを
    許す候補群）で検証する。ただし現行のベース指示にはこれらの
    フレーズが一切無いため、変更が無ければ新規観点のテストは
    必ず失敗する（Red を確認済みであること）。

経路の確認（現行コードの実態）:
    - ツール無効時: ``build_messages`` が返す system メッセージの
      内容は ``BASE_INSTRUCTION`` そのもの
      （tests/test_ai_tool_results_395.py の OFF テストも同契約）。
    - ツール有効時: ``run_consultation`` が system メッセージを
      ``BASE_INSTRUCTION + TOOL_CARD_GUIDANCE`` に差し替える。
      よって本ファイルでは、その連結文字列にもキーフレーズが
      含まれることを検証し、有効時にも一般原則が届くことを担保
      する。

    いずれも純粋関数・定数だけを見るため DB は不要で、スキップや
    セットアップエラーで失敗することはない。実時刻・実ネット
    ワークにも依存しない。
"""

from app.core import ai_consultation as ac

SKILL = "# 分析手順\nスキル本文のマーカーです。"
CONTEXT = "## 銘柄の事実\n文脈のマーカーです。"
REQUEST = "優待の継続性を重視して判断してください"

# 仕様の構成要素ごとのキーフレーズ候補群（いずれか1つがあればよい
# ものはタプルで列挙し、必須の語は単独で置く）。
MISSING_WORD = "不足"
UNOBTAINABLE_PHRASES = (
    "得られない",
    "取得できない",
    "得られなかった",
    "取得できなかった",
)
EXPLICIT_PHRASES = ("明示", "示すこと", "明記")
PROVISIONAL_WORD = "暫定判断"
UNABLE_WORD = "判断不能"
FINISH_PHRASES = ("回答を終える", "回答を終え", "述べて終える", "結論を述べて")
SPECULATION_WORD = "推測"
NO_ASSERTION_PHRASES = ("断定しない", "断定してはならない", "断定しないこと")


def _assert_contains_any(text, phrases, label):
    assert any(p in text for p in phrases), (
        f"ベース指示に{label}の趣旨の文言がありません"
        f"（候補 {phrases} のいずれも含まれません）: {text!r}"
    )


def _assert_convergence_instruction(text):
    """「収束の許可と不足の明示」の構成要素が一通り揃っていること。"""
    assert MISSING_WORD in text, (
        f"ベース指示に「不足」への言及がありません: {text!r}"
    )
    _assert_contains_any(text, UNOBTAINABLE_PHRASES, "取得を試みても得られない場合")
    _assert_contains_any(text, EXPLICIT_PHRASES, "不足している情報の明示")
    assert PROVISIONAL_WORD in text, (
        f"ベース指示に「暫定判断」への言及がありません: {text!r}"
    )
    assert UNABLE_WORD in text, (
        f"ベース指示に「判断不能」への言及がありません: {text!r}"
    )
    _assert_contains_any(text, FINISH_PHRASES, "判断を述べて回答を終えること")
    assert SPECULATION_WORD in text, (
        f"ベース指示に「推測」への言及がありません: {text!r}"
    )
    _assert_contains_any(text, NO_ASSERTION_PHRASES, "推測で断定しないこと")


# --------------------------------------- ベース指示そのものの新規観点

def test_base_instruction_states_missing_information_explicitly():
    text = ac.BASE_INSTRUCTION
    assert MISSING_WORD in text
    _assert_contains_any(text, UNOBTAINABLE_PHRASES, "取得を試みても得られない場合")
    _assert_contains_any(text, EXPLICIT_PHRASES, "不足している情報の明示")


def test_base_instruction_allows_provisional_or_unable_conclusion():
    text = ac.BASE_INSTRUCTION
    assert PROVISIONAL_WORD in text
    assert UNABLE_WORD in text
    _assert_contains_any(text, FINISH_PHRASES, "判断を述べて回答を終えること")


def test_base_instruction_forbids_asserting_from_speculation():
    text = ac.BASE_INSTRUCTION
    assert SPECULATION_WORD in text
    _assert_contains_any(text, NO_ASSERTION_PHRASES, "推測で断定しないこと")


def test_base_instruction_contains_all_convergence_elements():
    _assert_convergence_instruction(ac.BASE_INSTRUCTION)


# --------------------------------- ツール無効時（build_messages 経路）

def test_build_messages_system_contains_convergence_instruction():
    messages = ac.build_messages(SKILL, CONTEXT, REQUEST)
    assert messages[0]["role"] == "system"
    _assert_convergence_instruction(messages[0]["content"])


def test_convergence_instruction_is_in_system_not_user():
    # 一般原則はベース指示（system）側に置き、スキル本文・文脈・
    # 要望（user）側には混ぜないこと。
    messages = ac.build_messages(SKILL, CONTEXT, REQUEST)
    _assert_convergence_instruction(messages[0]["content"])
    user = messages[1]["content"]
    assert PROVISIONAL_WORD not in user
    assert UNABLE_WORD not in user


# --------------------------------- ツール有効時（連結される system）

def test_tools_enabled_system_still_contains_convergence_instruction():
    # run_consultation のツール有効時は system が
    # BASE_INSTRUCTION + TOOL_CARD_GUIDANCE になる。その連結でも
    # 一般原則が失われないこと（有効・無効を問わず適用される）。
    system = ac.BASE_INSTRUCTION + ac.TOOL_CARD_GUIDANCE
    _assert_convergence_instruction(system)
    # 収束の指示はカード利用案内より前（ベース指示側）にあること。
    assert system.index(PROVISIONAL_WORD) < system.index("read_result")


# ------------------------------------------------------------ 回帰観点

def test_existing_base_instruction_wording_preserved():
    # 既存の文言は追加後もそのまま残っていること（文言追加のみ）。
    text = ac.BASE_INSTRUCTION
    assert "あなたは株式の分析を支援するアシスタントです。" in text
    assert "回答はMarkdownで記述すること。" in text
    assert "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて回答し、" in text
    assert "文脈に無い事実を創作しないこと。" in text


def test_build_messages_order_and_structure_unchanged():
    # 組み立て順序（ベース指示 → スキル → 文脈 → 要望。見出し構成は
    # Issue #857）とメッセージ構成を確かめる。
    messages = ac.build_messages(SKILL, CONTEXT, REQUEST)
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[0]["content"] == ac.BASE_INSTRUCTION
    user = messages[1]["content"]
    assert user.index("## スキル：分析手順") < user.index("## 文脈") \
        < user.index("## 要望")
    assert user.index("## 要望") < user.index(REQUEST)


def test_build_messages_without_request_unchanged():
    messages = ac.build_messages(SKILL, CONTEXT, "")
    assert messages[0]["content"] == ac.BASE_INSTRUCTION
    assert messages[1]["content"] == (
        "## スキル：分析手順\n\nスキル本文のマーカーです。\n\n"
        "## 文脈\n\n### 銘柄の事実\n文脈のマーカーです。")
    assert "## 要望" not in messages[1]["content"]
