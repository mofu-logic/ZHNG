"""Yahoo!ファイナンス日本からの日経平均取得に使うパース（#502）。

銘柄ごとの取得（株価・銘柄名・市場・業種・配当予想）は株式
相場表とJ-Quantsへ移行済みで、Yahoo依存として残るのは日経平均
だけである。UA は他取引所の日報PDF取得でも共用する。
"""
import re

from bs4 import BeautifulSoup

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)


def _has_class_prefix(tag, prefix):
    return any(c.startswith(prefix) for c in (tag.get("class") or []))


def _first_with_class_prefix(root, prefix):
    for el in root.find_all(True):
        if _has_class_prefix(el, prefix):
            return el
    return None


def _to_float(text):
    try:
        return float(text.replace(",", ""))
    except ValueError:
        return None


def _styled_number_value(element):
    if element is None:
        return None
    m = re.match(r"[\d,\.]+", element.get_text().strip())
    return _to_float(m.group(0)) if m else None


def _first_styled_value(root):
    for el in root.find_all(True):
        if _has_class_prefix(el, "_StyledNumber__value_"):
            value = _styled_number_value(el)
            if value is not None:
                return value
    return None


def _field_name(term):
    parts = []
    for el in term.find_all(True):
        if _has_class_prefix(el, "_DataListItem__name_") or _has_class_prefix(
            el, "_DataListItem__sub_"
        ):
            parts.append(el.get_text().strip())
    return "".join(parts)


def _fields_from_soup(soup):
    fields = {}
    for term in soup.find_all("dt"):
        if not _has_class_prefix(term, "_DataListItem__term_"):
            continue
        dd = term.find_next_sibling("dd")
        if dd is None:
            continue
        name = _field_name(term)
        if not name or name in fields:
            continue
        value = _first_styled_value(dd)
        if value is not None:
            fields[name] = value
    return fields


def parse_index_page(html):
    """Nikkei 225 page (quote/998407.O): the main value sits in a
    _CommonPriceBoard__price_ element; the generic _PriceBoard board
    is a different index (e.g. TOPIX) that appears earlier, so it
    must not be used. A board without a value means no price."""
    soup = BeautifulSoup(html, "html.parser")
    board = _first_with_class_prefix(soup, "_CommonPriceBoard__price_")
    price = _first_styled_value(board) if board is not None else None
    return price, _fields_from_soup(soup)
