"""AI回答 Markdown の安全な描画（Issue #75 第2段）。

モデルが返した Markdown をそのまま描画する。生 HTML は描画前に
除去し（スクリプト等の危険な要素は内容ごと落とす）、生成した
HTML も許可タグ・属性だけに絞る（サニタイズ）。
"""
import html
import re

from bs4 import BeautifulSoup

_ALLOWED_TAGS = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "code",
    "pre", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th",
    "td", "a", "blockquote", "hr", "br",
}
# 終了側の並びが始まらない文字だけを進める形（tempered greedy token）
# を所有量指定子にして、後戻りによる超線形の性能低下を避ける
# （Issue #803）。最初に現れる終了側で止まる点は従来と同じ。
_DANGEROUS_BLOCK = re.compile(
    r"<(script|style|iframe|object|embed|form|textarea|title)\b"
    r"(?:(?!</\1\s*>).)*+</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_COMMENT = re.compile(r"<!--(?:[^-]|-(?!->))*+-->", re.DOTALL)
_ANY_TAG = re.compile(
    r"<!--(?:[^-]|-(?!->))*+-->|<[^>]++>", re.DOTALL)
_HEADING = re.compile(r"^(#{1,6})\s++(.*)$")
_UL_ITEM = re.compile(r"^\s*+[-*]\s++(.*)$")
_OL_ITEM = re.compile(r"^\s*+\d++[.)]\s++(.*)$")
_TABLE_SEP = re.compile(r"^\|?[\s:|-]+\|?$")
_HRULE = re.compile(r"^\s*(-{3,}|\*{3,})\s*$")


def _is_fence(line):
    return line.strip().startswith("```")


def _dangerous_line_indexes(text):
    # 危険ブロックの範囲は、レンダラー自身の _DANGEROUS_BLOCK が元の
    # テキスト上で一致する範囲と同一とする。その範囲内にある行だけを
    # 危険ブロック内としてフェンス判定から外す。コメントは _ANY_TAG で
    # 除去される対象であり、その中のタグ名はブロックを構成しないため、
    # 一致の検出前に空白へ置換する（改行は保持し行番号をずらさない）。
    masked = _COMMENT.sub(
        lambda m: "".join(chr(10) if c == chr(10) else " " for c in m.group(0)),
        text,
    )
    spans, pos = [], 0
    for part in text.splitlines(True):
        spans.append((pos, pos + len(part)))
        pos += len(part)
    return {
        idx
        for m in _DANGEROUS_BLOCK.finditer(masked)
        for idx, (start, end) in enumerate(spans)
        if start < m.end() and m.start() < end
    }


def _stripped_lines(text):
    # フェンス判定は元の行だけで行い、(行, フェンス区切りか) の組で返す。
    # タグ除去後の行で再判定すると、除去で生じた ``` 行をフェンスと誤認
    # するため、render_markdown はこの判定結果をそのまま使う。
    # フェンス内はタグを除去せず、そのまま残す（描画時にエスケープする）。
    out, buf = [], []

    def flush_plain():
        if buf:
            seg = _DANGEROUS_BLOCK.sub("", "\n".join(buf))
            out.extend((line, False)
                       for line in _ANY_TAG.sub("", seg).splitlines())
            buf.clear()

    dangerous = _dangerous_line_indexes(text or "")
    in_fence = False
    for idx, line in enumerate((text or "").splitlines()):
        if _is_fence(line) and (in_fence or idx not in dangerous):
            if not in_fence:
                flush_plain()
            in_fence = not in_fence
            out.append((line, True))
        elif in_fence:
            out.append((line, False))
        else:
            buf.append(line)
    flush_plain()
    return out


def _inline(text):
    out = html.escape(text)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", out)

    def _link(m):
        label, url = m.group(1), m.group(2)
        if url.startswith(("http://", "https://", "mailto:", "/", "#")):
            return f'<a href="{url}">{label}</a>'
        return label

    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _link, out)


def _table_cells(line):
    parts = line.strip().strip("|").split("|")
    return [p.strip() for p in parts]


def _render_table(lines):
    header = _table_cells(lines[0])
    out = ["<table><thead><tr>"]
    out += [f"<th>{_inline(c)}</th>" for c in header]
    out.append("</tr></thead><tbody>")
    for line in lines[2:]:
        cells = _table_cells(line)
        out.append("<tr>" + "".join(
            f"<td>{_inline(c)}</td>" for c in cells) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _append_table(lines, i, blocks):
    table = [lines[i], lines[i + 1]]
    i += 2
    while i < len(lines) and lines[i].lstrip().startswith("|"):
        table.append(lines[i])
        i += 1
    blocks.append(_render_table(table))
    return i


def _is_table_start(lines, i):
    return (
        lines[i].lstrip().startswith("|")
        and i + 1 < len(lines)
        and _TABLE_SEP.match(lines[i + 1].strip())
        and "-" in lines[i + 1]
    )


def _append_fence(entries, i, blocks):
    i += 1
    content = []
    while i < len(entries) and not entries[i][1]:
        content.append(entries[i][0])
        i += 1
    if i < len(entries):
        i += 1
    blocks.append(f"<pre>{html.escape(chr(10).join(content))}</pre>")
    return i


def render_markdown(text):
    """Markdown 文字列をサニタイズ済み HTML に変換する。"""
    entries = _stripped_lines(text)
    lines = [line for line, _ in entries]
    blocks, para, items, list_tag = [], [], [], None

    def flush():
        nonlocal para, items, list_tag
        if para:
            blocks.append(f"<p>{_inline(' '.join(para))}</p>")
            para = []
        if items:
            body = "".join(f"<li>{_inline(it)}</li>" for it in items)
            blocks.append(f"<{list_tag}>{body}</{list_tag}>")
            items, list_tag = [], None

    i = 0
    while i < len(lines):
        line = lines[i]
        if entries[i][1]:
            flush()
            i = _append_fence(entries, i, blocks)
            continue
        if _is_table_start(lines, i):
            flush()
            i = _append_table(lines, i, blocks)
            continue
        heading = _HEADING.match(line)
        ul_item = _UL_ITEM.match(line)
        ol_item = _OL_ITEM.match(line) if ul_item is None else None
        list_item = ul_item or ol_item
        if heading:
            flush()
            level = len(heading.group(1))
            blocks.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif not line.strip():
            flush()
        elif list_item is not None:
            if para:
                flush()
            tag = "ul" if ul_item is not None else "ol"
            if list_tag != tag:
                flush()
                list_tag = tag
            items.append(list_item.group(1))
        elif _HRULE.match(line):
            flush()
            blocks.append("<hr>")
        else:
            para.append(line.strip())
        i += 1
    flush()
    return _sanitize("".join(blocks))


def _sanitize(rendered):
    soup = BeautifulSoup(rendered, "html.parser")
    for tag in soup.find_all(True):
        if tag.name not in _ALLOWED_TAGS:
            tag.unwrap()
            continue
        for attr in list(tag.attrs):
            if attr != "href":
                del tag.attrs[attr]
    return "".join(str(c) for c in soup.contents)
