"""Issue #384: AI回答レンダラーのフェンス付きコードブロック対応。

render_markdown は純粋関数なので DB 不要。
フェンス（``` で始まる行から次の ``` の行まで）を整形済みブロック
<pre> として描画し、フェンス内はエスケープのみでインライン装飾を
適用しないことを固定する。
"""
import re

from app.core import ai_markdown as md


def _pre_contents(out):
    return re.findall(r"<pre>(.*?)</pre>", out, re.DOTALL)


def test_fence_with_language_label_renders_pre():
    text = "```text\nhello fence\nsecond line\n```\n"
    out = md.render_markdown(text)
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert "hello fence\nsecond line" in pres[0]
    assert "```" not in out
    assert "`" not in out
    assert "text" not in out


def test_fence_without_label_renders_pre():
    text = "```\nplain block\nline2\n```\n"
    out = md.render_markdown(text)
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert "plain block\nline2" in pres[0]
    assert "```" not in out
    assert "`" not in out


def test_fence_preserves_multiline_content():
    text = "```text\n行1\n行2\n行3\n```\n"
    out = md.render_markdown(text)
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert "行1\n行2\n行3" in pres[0]


def test_fence_content_is_not_inline_decorated():
    text = "```\n**太字** と `code` と [リンク](https://example.com)\n```\n"
    out = md.render_markdown(text)
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert "**太字**" in pres[0]
    assert "`code`" in pres[0]
    assert "[リンク](https://example.com)" in pres[0]
    assert "<strong>" not in out
    assert "<code>" not in out
    assert "<a " not in out


def test_fence_content_html_is_escaped_not_tag():
    text = "```\n<b>太字タグ</b> と <script>alert(1)</script>\n```\n"
    out = md.render_markdown(text)
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert "&lt;b&gt;" in pres[0]
    assert "<b>" not in out
    assert "<script" not in out


def test_unclosed_fence_renders_to_end():
    text = "前段落です。\n\n```text\n閉じられない\nブロックです"
    out = md.render_markdown(text)
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert "閉じられない\nブロックです" in pres[0]
    assert "```" not in out
    assert "前段落です" in out


def test_mixed_document_regression():
    text = (
        "# 見出しです\n\n"
        "導入の段落です。\n\n"
        "```text\nフェンスの中身\n```\n\n"
        "| 列A | 列B |\n| --- | --- |\n| 値1 | 値2 |\n\n"
        "- 項目1\n- 項目2\n\n"
        "締めの段落で **強調** です。\n"
    )
    out = md.render_markdown(text)
    assert "<h1>見出しです</h1>" in out
    assert "<p>導入の段落です。</p>" in out
    assert "<table>" in out and "<th>列A</th>" in out and "<td>値1</td>" in out
    assert "<ul><li>項目1</li><li>項目2</li></ul>" in out
    assert "<strong>強調</strong>" in out
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert "フェンスの中身" in pres[0]
    assert "```" not in out


def test_consult26_excerpt_fence():
    # 実在の相談 id=26 の回答文抜粋（/tmp/consult26_answer.md 562〜572行付近）
    text = (
        "### 案C：既存の4,000円注文を維持する場合\n\n"
        "```text\n"
        "4,000円は「妥協上限」\n"
        "```\n\n"
        "利点：\n\n"
        "- 優待込みで4.6%台\n"
        "- 予想配当160円で4.0%\n"
        "- 100株で40万円から買える\n"
    )
    out = md.render_markdown(text)
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert "4,000円は「妥協上限」" in pres[0]
    assert "```" not in out
    assert "`" not in out
    assert "案C：既存の4,000円注文を維持する場合" in out
    assert "<li>優待込みで4.6%台</li>" in out


def test_tag_wrapped_fence_line_is_not_a_fence():
    # 元の行は ``` で始まらない（タグで包まれている）ためフェンスではない。
    # タグ除去後に生じた ``` 行をフェンスと誤認しないこと（要対応-1 ケースA）。
    out = md.render_markdown('before\n<b>```</b>\nafter plain\n')
    assert out == '<p>before ``` after plain</p>'


def test_fence_line_inside_dangerous_block_is_dropped_with_block():
    # 危険ブロック <script>…</script> 内の ``` 行はフェンスではない。
    # ブロックは内容ごと落とし、後続の本文は通常の段落になること（要対応-1 ケースB）。
    out = md.render_markdown('<script>\n```\n</script>\nbody text\n')
    assert out == '<p>body text</p>'


def test_fence_after_comment_mentioning_dangerous_tag():
    # コメント内のタグ名は _ANY_TAG で除去される対象で危険ブロックではない。
    # コメント行の後に置かれた正規のフェンスは pre になること（再要対応-1 変種1）。
    out = md.render_markdown('<!-- <script> -->\n```\ncode\n```\n')
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert pres[0] == 'code'


def test_fence_after_inline_code_mentioning_open_dangerous_tag():
    # インラインコード内で開きタグだけに言及する文の後のフェンスは
    # pre になること（再要対応-1 変種2）。
    out = md.render_markdown('`<script>` タグについて\n```\ncode\n```\n')
    pres = _pre_contents(out)
    assert len(pres) == 1
    assert pres[0] == 'code'


def test_fence_after_plain_text_mentioning_open_dangerous_tag():
    # 通常文で開きタグだけに言及する文の後のフェンスは pre になること
    # （再要対応-1 変種3）。script と iframe の両方で確認する。
    for tag in ('script', 'iframe'):
        out = md.render_markdown(f'<{tag}> タグについて\n```\ncode\n```\n')
        pres = _pre_contents(out)
        assert len(pres) == 1
        assert pres[0] == 'code'
