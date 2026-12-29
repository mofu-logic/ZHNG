"""Issue #830: AI相談でスキルのフロントマターをモデルへ渡さない。

フロントマター（name／description）は人間がスキルを選ぶための
情報であり、モデルへ渡す文面からは除去する。保存形式・API検証・
画面表示・相談レコードの控えは変えないため、ここではモデルへ
渡る組み立て結果（build_messages）だけを固定する。

除去の境界:
- 認識できるフロントマター（先頭の --- で始まり、閉じの --- が
  あり、name があるもの）だけを除去する。
- フロントマターが無い文面、閉じていない文面、name の無い
  区切りブロックは、本文を失わないようそのまま渡す。
- 本文先頭の見出しは残し、除去後に残る本文先頭の空行は落とす。
- 本文中のコードフェンス内の区切り（---）は本文として残す。
- 本文が空（フロントマターだけ）のスキルでは、スキルの手順を
  前提とする要望の橋渡し文を付けない。
"""

from app.core.ai_prompt import BASE_INSTRUCTION, REQUEST_BRIDGE, build_messages

CONTEXT = "## 銘柄の事実\n文脈のマーカーです。"
REQUEST = "追加の要望マーカーです。"
NAME_MARKER = "skill-name-marker-830"
DESCRIPTION_MARKER = "skill-description-marker-830"

FRONTMATTER = (
    "---\n"
    f"name: {NAME_MARKER}\n"
    f"description: {DESCRIPTION_MARKER}\n"
    "---\n"
)


def _expected(user_content):
    return [
        {"role": "system", "content": BASE_INSTRUCTION},
        {"role": "user", "content": user_content},
    ]


def _assert_frontmatter_absent(messages):
    for message in messages:
        assert NAME_MARKER not in message["content"]
        assert DESCRIPTION_MARKER not in message["content"]


def test_frontmatter_removed_and_body_heading_kept():
    skill = FRONTMATTER + "\n# 分析手順\nスキル本文のマーカーです。"
    messages = build_messages(skill, CONTEXT, REQUEST)
    assert messages == _expected("\n\n".join([
        "# 分析手順\nスキル本文のマーカーです。",
        CONTEXT,
        f"## 要望\n{REQUEST_BRIDGE}\n{REQUEST}",
    ]))
    _assert_frontmatter_absent(messages)


def test_frontmatter_removed_when_heading_follows_immediately():
    skill = FRONTMATTER + "# 分析手順\nスキル本文のマーカーです。"
    messages = build_messages(skill, CONTEXT, "")
    assert messages == _expected(
        "# 分析手順\nスキル本文のマーカーです。\n\n" + CONTEXT)
    _assert_frontmatter_absent(messages)


def test_frontmatter_with_extra_fields_removed():
    skill = (
        "---\n"
        f"name: \"{NAME_MARKER}\"\n"
        f"description: {DESCRIPTION_MARKER}: 補足\n"
        "version: 1\n"
        "---\n"
        "\n\n本文だけが残ります。"
    )
    messages = build_messages(skill, CONTEXT, "")
    assert messages == _expected("本文だけが残ります。\n\n" + CONTEXT)
    _assert_frontmatter_absent(messages)


def test_crlf_frontmatter_removed():
    skill = (
        "---\r\n"
        f"name: {NAME_MARKER}\r\n"
        f"description: {DESCRIPTION_MARKER}\r\n"
        "---\r\n"
        "\r\n"
        "# 分析手順\r\nスキル本文のマーカーです。"
    )
    messages = build_messages(skill, CONTEXT, "")
    assert messages == _expected(
        "# 分析手順\r\nスキル本文のマーカーです。\n\n" + CONTEXT)
    _assert_frontmatter_absent(messages)


def test_skill_without_frontmatter_is_unchanged():
    skill = "# 分析手順\nスキル本文のマーカーです。"
    messages = build_messages(skill, CONTEXT, REQUEST)
    assert messages == _expected("\n\n".join([
        skill,
        CONTEXT,
        f"## 要望\n{REQUEST_BRIDGE}\n{REQUEST}",
    ]))


def test_code_fence_separator_in_body_is_kept():
    body = (
        "# 分析手順\n\n"
        "```markdown\n"
        "---\n"
        "name: コードフェンス内の例\n"
        "---\n"
        "```\n\n"
        "フェンスの後の本文です。"
    )
    messages = build_messages(FRONTMATTER + "\n" + body, CONTEXT, "")
    assert messages == _expected(body + "\n\n" + CONTEXT)
    _assert_frontmatter_absent(messages)


def test_code_fence_at_start_without_frontmatter_is_unchanged():
    skill = (
        "```markdown\n"
        "---\n"
        f"name: {NAME_MARKER}\n"
        "---\n"
        "```"
    )
    messages = build_messages(skill, CONTEXT, "")
    assert messages == _expected(skill + "\n\n" + CONTEXT)


def test_horizontal_rule_in_body_is_kept():
    body = "# 分析手順\n\n---\n\n区切りの後の本文です。"
    messages = build_messages(FRONTMATTER + "\n" + body, CONTEXT, "")
    assert messages == _expected(body + "\n\n" + CONTEXT)


def test_unclosed_frontmatter_like_text_is_unchanged():
    skill = f"---\nname: {NAME_MARKER}\n# 分析手順\nスキル本文です。"
    messages = build_messages(skill, CONTEXT, "")
    assert messages == _expected(skill + "\n\n" + CONTEXT)


def test_separator_block_without_name_is_unchanged():
    skill = (
        "---\n"
        f"description: {DESCRIPTION_MARKER}\n"
        "---\n"
        "# 分析手順\nスキル本文です。"
    )
    messages = build_messages(skill, CONTEXT, "")
    assert messages == _expected(skill + "\n\n" + CONTEXT)


def test_frontmatter_only_skill_has_no_bridge():
    messages = build_messages(FRONTMATTER + "\n  \n", CONTEXT, REQUEST)
    assert messages == _expected(
        "\n\n" + CONTEXT + f"\n\n## 要望\n{REQUEST}")
    _assert_frontmatter_absent(messages)
    assert REQUEST_BRIDGE not in messages[1]["content"]


def test_empty_skill_is_unchanged():
    messages = build_messages("", CONTEXT, REQUEST)
    assert messages == _expected(
        "\n\n" + CONTEXT + f"\n\n## 要望\n{REQUEST}")


def test_whitespace_only_skill_has_no_bridge():
    messages = build_messages("  \n", CONTEXT, REQUEST)
    assert messages == _expected(
        "  \n\n\n" + CONTEXT + f"\n\n## 要望\n{REQUEST}")
    assert REQUEST_BRIDGE not in messages[1]["content"]
