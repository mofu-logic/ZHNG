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
_DANGEROUS_BLOCK = re.compile(
    r"<(script|style|iframe|object|embed|form|textarea|title)\b.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_ANY_TAG = re.compile(r"<!--.*?-->|<[^>]+>", re.DOTALL)
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_UL_ITEM = re.compile(r"^\s*[-*]\s+(.*)$")
_OL_ITEM = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_TABLE_SEP = re.compile(r"^\|?[\s:|-]+\|?$")
_HRULE = re.compile(r"^\s*(-{3,}|\*{3,})\s*$")


def _is_fence(line):
    return line.strip().startswith("```")


def _strip_raw_html(text):
    # フェンス内はタグを除去せず、そのまま残す（描画時にエスケープする）。
    out, buf = [], []

    def flush_plain():
        if buf:
            seg = _DANGEROUS_BLOCK.sub("", "\n".join(buf))
            out.extend(_ANY_TAG.sub("", seg).splitlines())
            buf.clear()

    in_fence = False
    for line in (text or "").splitlines():
        if _is_fence(line):
            if not in_fence:
                flush_plain()
            in_fence = not in_fence
            out.append(line)
        elif in_fence:
            out.append(line)
        else:
            buf.append(line)
    flush_plain()
    return "\n".join(out)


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


def _append_fence(lines, i, blocks):
    i += 1
    content = []
    while i < len(lines) and not _is_fence(lines[i]):
        content.append(lines[i])
        i += 1
    if i < len(lines):
        i += 1
    blocks.append(f"<pre>{html.escape(chr(10).join(content))}</pre>")
    return i


def render_markdown(text):
    """Markdown 文字列をサニタイズ済み HTML に変換する。"""
    lines = _strip_raw_html(text).splitlines()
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
        if _is_fence(line):
            flush()
            i = _append_fence(lines, i, blocks)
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
