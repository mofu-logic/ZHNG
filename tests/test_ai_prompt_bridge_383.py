"""Issue #383: AI相談のプロンプト橋渡し文と銘柄詳細画面の注意点表示。

仕様1: プロンプト組み立ての橋渡し文
    対象は ``app.core.ai_consultation.build_messages(skill_markdown,
    context, request)``。現状は user_parts = [skill_markdown, context]
    に、要望があれば ``## 要望\\n<要望文>`` を追加する。

    - スキルあり＋追加要望あり の場合にのみ、要望セクションの冒頭
      （``## 要望`` 見出しの直後、要望本文の前）に橋渡し文を挿入する。
      挿入後の要望セクションの形は、本ファイルで次のとおりに固定する:
      ``## 要望\\n<橋渡し文>\\n<要望文（前後の空白は現状どおり除去）>``
    - スキル無し＋要望あり、スキルあり＋要望無し、両方無し の3通りは、
      現状の組み立て結果と完全同一（バイト単位で一致）でなければ
      ならない（回帰防止）。
    - 空白のみの要望は「要望無し」として扱う（現状仕様の踏襲）。

    スキル有無の判定前提について確認した実態（2026-12-10）:
    - 呼び出し側（``web/app/routes/ai_consultations.py``）ではスキルは
      必須であり、``skill_id`` で引いたスキルの ``markdown`` がそのまま
      保存され、見つからなければ 404 になる。銘柄詳細画面のスキル
      選択欄（``stock_detail.html`` の select）にも空の選択肢は無い。
      したがって「スキル未選択時に空文字が渡る」という経路は現行の
      呼び出し側には存在しない。
    - よって本ファイルでは、単位関数 ``build_messages`` に対する直接の
      契約として「スキルあり = skill_markdown が空でないこと」
      「スキル無し = skill_markdown が空文字であること」と定義する。

仕様2: 銘柄詳細画面の注意点表示
    対象は銘柄詳細画面（GET /stocks/{code}）のAI相談節。「追加の要望」
    欄の下に、次の3点を（この順で）常時表示する:
    - 「聞きたいことは1つに絞ると、回答の精度が上がります」
    - 「金額は『1株いくらで買えば』のように具体的に書いてください」
    - 「AIにはこの画面の情報に加え、財務系列・配当履歴・有報の
      定性情報・計算済み指標などを渡します。ご自身の計画などの
      前提は要望に書いてください」
    テストは ``tests/test_stock_detail.py`` /
    ``tests/test_ai_timeout_display_375.py`` のパターンに倣い、
    描画された詳細画面のHTML（タグを落として正規化したテキスト）に
    この3文が含まれることを検証する。実時刻・実ネットワークには
    依存しない（接続・スキルの登録はテスト用エンドポイントと
    偽キーで行う）。

Red の確認（想定）: 現行の ``build_messages`` は橋渡し文を挿入せず、
現行の ``stock_detail.html`` のAI相談節にも上記3文は無い。したがって
橋渡し文のテストと注意点表示のテストはその不在を理由に失敗し、
回帰防止の3通り＋空白要望のテストは現状どおり合格する想定。
セットアップ由来のエラー（DB接続等）では失敗しないこと。
"""

import html as html_lib
import re

from conftest import seed_settings

from app.core import ai_consultation as ac

BRIDGE = (
    "以下は今回の相談での追加要望です。"
    "スキルの手順で分析し、その結果をもとに追加の要望への"
    "見解を述べてください。"
)

SKILL = "# 分析手順\nスキル本文のマーカーです。"
CONTEXT = "## 銘柄の事実\n文脈のマーカーです。"
# Issue #857 の見出し構成での期待値
SKILL_SECTION = "## スキル：分析手順\n\nスキル本文のマーカーです。"
CONTEXT_SECTION = "## 文脈\n\n### 銘柄の事実\n文脈のマーカーです。"
REQUEST = "優待の継続性を重視して判断してください"


def _messages(user_content):
    return [
        {"role": "system", "content": ac.BASE_INSTRUCTION},
        {"role": "user", "content": user_content},
    ]


def _current_style(skill_section, with_request):
    """橋渡し文なしの組み立て結果（#857 の見出し構成）。"""
    parts = []
    if skill_section:
        parts.append(skill_section)
    parts.append(CONTEXT_SECTION)
    if with_request:
        parts.append(f"## 要望\n{REQUEST}")
    return _messages("\n\n".join(parts))


# ------------------------------------------- 仕様1: 橋渡し文の挿入

def test_bridge_inserted_when_skill_and_request_present():
    expected = _messages("\n\n".join([
        SKILL_SECTION,
        CONTEXT_SECTION,
        f"## 要望\n{BRIDGE}\n{REQUEST}",
    ]))
    messages = ac.build_messages(SKILL, CONTEXT, REQUEST)
    assert messages == expected
    user = messages[1]["content"]
    assert user.count(BRIDGE) == 1
    # 橋渡し文は要望見出しの直後、要望本文の前にあること。
    assert user.index("## 要望") < user.index(BRIDGE) < user.index(REQUEST)


def test_bridge_inserted_and_request_stripped_when_padded():
    # 要望の前後の空白は現状どおり除去したうえで橋渡し文を挿入する。
    expected = _messages("\n\n".join([
        SKILL_SECTION,
        CONTEXT_SECTION,
        f"## 要望\n{BRIDGE}\n{REQUEST}",
    ]))
    assert ac.build_messages(
        SKILL, CONTEXT, f"  {REQUEST}\n") == expected


# --------------------------------- 仕様1: 回帰防止（現状と完全同一）

def test_no_skill_with_request_is_unchanged():
    messages = ac.build_messages("", CONTEXT, REQUEST)
    assert messages == _current_style(None, with_request=True)
    assert BRIDGE not in messages[1]["content"]


def test_skill_without_request_is_unchanged():
    messages = ac.build_messages(SKILL, CONTEXT, "")
    assert messages == _current_style(SKILL_SECTION, with_request=False)
    assert BRIDGE not in messages[1]["content"]
    assert "## 要望" not in messages[1]["content"]


def test_no_skill_no_request_is_unchanged():
    messages = ac.build_messages("", CONTEXT, "")
    assert messages == _current_style(None, with_request=False)
    assert BRIDGE not in messages[1]["content"]
    assert "## 要望" not in messages[1]["content"]


def test_skill_with_blank_request_treated_as_no_request():
    messages = ac.build_messages(SKILL, CONTEXT, "  \n\t ")
    assert messages == _current_style(SKILL_SECTION, with_request=False)
    assert BRIDGE not in messages[1]["content"]
    assert "## 要望" not in messages[1]["content"]


def test_no_skill_with_blank_request_treated_as_no_request():
    messages = ac.build_messages("", CONTEXT, "   ")
    assert messages == _current_style(None, with_request=False)
    assert BRIDGE not in messages[1]["content"]
    assert "## 要望" not in messages[1]["content"]


# ------------------------------------------- 仕様2: 詳細画面の注意点

CODE = "9999"

NOTES = [
    "聞きたいことは1つに絞ると、回答の精度が上がります",
    "金額は『1株いくらで買えば』のように具体的に書いてください",
    (
        "AIにはこの画面の情報に加え、財務系列・配当履歴・有報の"
        "定性情報・計算済み指標などを渡します。"
        "ご自身の計画などの前提は要望に書いてください"
    ),
]

_SKILL_MD = (
    "---\n"
    "name: consult-skill-383\n"
    "description: テスト用スキル\n"
    "---\n"
    "\n"
    "# 分析手順\n\n手順に従って分析してください。\n"
)


def _text(raw_html):
    """タグを落として空白を正規化したテキスト。"""
    stripped = re.sub(r"<[^>]+>", " ", raw_html)
    return re.sub(r"\s+", " ", html_lib.unescape(stripped)).strip()


def _ai_section(raw_html):
    """見出し「AI相談」を持つ h2 節の HTML（次の h2 の手前まで）。"""
    matches = list(re.finditer(r"<h2[^>]*>(.*?)</h2>", raw_html, re.S))
    for i, m in enumerate(matches):
        if "AI相談" in _text(m.group(1)):
            end = (
                matches[i + 1].start()
                if i + 1 < len(matches) else len(raw_html))
            return raw_html[m.start():end]
    raise AssertionError(f"節「AI相談」の見出し（h2）がありません: {raw_html!r}")


def _detail_page_with_ai_form(client, db):
    """AI相談フォームが表示される状態の銘柄詳細画面を返す。

    銘柄・接続・スキルを揃え、「追加の要望」欄のあるフォームが
    描画される前提を作る。接続とスキルの登録は既存テストと同様に
    テスト用エンドポイント・偽キーで行う（実ネットワーク不使用）。
    """
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '注意点銘柄',"
        " '東証')", (CODE,))
    db.commit()
    conn = client.post("/api/v1/ai-connections", json={
        "name": "テスト接続",
        "endpoint": "https://ai.example.test/v1",
        "api_key": "test-only-fake-key-383",
        "model": "model-a",
    })
    assert conn.status_code in (200, 201), conn.text
    skill = client.post("/api/v1/ai-skills", json={"markdown": _SKILL_MD})
    assert skill.status_code in (200, 201), skill.text
    seed_settings(db)
    r = client.get(f"/stocks/{CODE}")
    assert r.status_code == 200, r.text
    assert "追加の要望" in _text(_ai_section(r.text)), (
        "AI相談節に「追加の要望」欄が表示されていません"
    )
    return r.text


def test_detail_page_shows_three_ai_notes(client, db):
    page = _detail_page_with_ai_form(client, db)
    text = _text(_ai_section(page))
    for note in NOTES:
        assert note in text, (
            f"AI相談節に注意点「{note}」が表示されていません"
        )


def test_detail_page_notes_are_below_request_field_in_order(client, db):
    page = _detail_page_with_ai_form(client, db)
    text = _text(_ai_section(page))
    request_pos = text.index("追加の要望")
    note_positions = []
    for note in NOTES:
        assert note in text, (
            f"AI相談節に注意点「{note}」が表示されていません"
        )
        note_positions.append(text.index(note))
    assert all(pos > request_pos for pos in note_positions), (
        "注意点が「追加の要望」欄より下に表示されていません: "
        f"要望欄={request_pos}, 注意点={note_positions}"
    )
    assert note_positions == sorted(note_positions), (
        f"注意点が仕様の順序で表示されていません: {note_positions}"
    )
