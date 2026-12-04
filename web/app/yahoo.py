"""Yahoo!ファイナンス日本からの株価・銘柄情報の取得とパース。

取得元は Yahoo!ファイナンス日本の銘柄ページに統一する。
DB には依存しない（fetch_all 側が保存を担う）。
"""
import re

from bs4 import BeautifulSoup
import httpx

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


def _styled_number_value(element):
    if element is None:
        return None
    # The element text may carry a range or a suffix after the number
    # (e.g. the 値幅制限 value "3,800〜5,200"); the value is the
    # leading numeric run, as the old regex captured it. A text with
    # no leading number ("---") has no value.
    m = re.match(r"[\d,\.]+", element.get_text().strip())
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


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
        elif name.startswith("PER"):
            # PER is rendered like （連）11.17 倍 without a styled number span.
            pm = re.search(r"([\d,\.]+)\s*倍", dd.get_text())
            if pm:
                try:
                    fields[name] = float(pm.group(1).replace(",", ""))
                except ValueError:
                    pass
    return fields


def _page_fields(html):
    return _fields_from_soup(BeautifulSoup(html, "html.parser"))


# Yahoo! Finance Japan quote pages are suffixed per exchange:
# .T Tokyo, .N Nagoya, .S Sapporo, .F Fukuoka (verified live:
# 2928 RIZAP is .S only, 1771 is .F only).
EXCHANGE_SUFFIXES = (("T", "東証"), ("N", "名証"), ("S", "札証"), ("F", "福証"))


def suffix_for_market(market):
    for suffix, name in EXCHANGE_SUFFIXES:
        if name == market:
            return suffix
    return "T"


def _fallback_price(soup):
    seen_board = False
    for el in soup.find_all(True):
        if not seen_board:
            if any("_PriceBoard" in c for c in (el.get("class") or [])):
                seen_board = True
            else:
                continue
        if _has_class_prefix(el, "_StyledNumber__value_"):
            return _styled_number_value(el)
    return None


def parse_jp_page(html):
    """Extract the current price and the labeled data-list values from a
    Yahoo! Finance Japan quote page (finance.yahoo.co.jp/quote/{code}.T|.N|.S|.F).

    The price is read from the _CommonPriceBoard__price_ board only,
    scoped to that element. When the common board exists it is
    authoritative: a board showing "---" (no trades today) means
    there is no price, and the numbers behind the board (the price
    change label, the PTS price, the data list) must not be picked up
    instead. Pages without the common board (the old layout) fall
    back to the first styled number after a _PriceBoard element,
    decimals included.
    """
    soup = BeautifulSoup(html, "html.parser")
    board = _first_with_class_prefix(soup, "_CommonPriceBoard__price_")
    if board is not None:
        price = _first_styled_value(board)
    else:
        price = _fallback_price(soup)
    return price, _fields_from_soup(soup)


def parse_stock_name(html, code):
    """The quote page <title> looks like
    'ソフトバンクグループ(株)【9984】：株価・株式情報 ... - Yahoo!ファイナンス'."""
    m = re.search(r"<title>(.*?)【" + re.escape(code) + "】", html, re.S)
    return m.group(1).strip() if m else None


def parse_index_page(html):
    """Nikkei 225 page (quote/998407.O): the main value sits in a
    _CommonPriceBoard__price_ element; the generic _PriceBoard board
    is a different index (e.g. TOPIX) that appears earlier, so it
    must not be used. A board without a value means no price."""
    soup = BeautifulSoup(html, "html.parser")
    board = _first_with_class_prefix(soup, "_CommonPriceBoard__price_")
    price = _first_styled_value(board) if board is not None else None
    return price, _fields_from_soup(soup)


def parse_profile_page(html):
    """Industry classification from the Yahoo! Finance Japan profile
    page (quote/{code}.{suffix}/profile): a table row labelled
    業種分類 whose value is the industry name (linked to a search
    or plain text)."""
    soup = BeautifulSoup(html, "html.parser")
    for th in soup.find_all("th"):
        if th.get_text().strip() != "業種分類":
            continue
        td = th.find_next_sibling("td")
        if td is None:
            return None
        name = td.get_text().strip()
        return name if name else None
    return None


async def fetch_one_quote(code, *, allow_no_price=False):
    """Fetch one code right now (used when a purchase candidate is
    registered). Tries each exchange suffix in EXCHANGE_SUFFIXES order.
    A 404 means the code is not on that exchange; any other non-200
    answer is treated as transient, so the walk moves on to the next
    suffix and only surfaces the last such error when every suffix
    failed that way. Returns (market, name, price, fields); raises
    RuntimeError when the code cannot be fetched at all."""
    last_error = None
    async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=25) as client:
        for suffix, market in EXCHANGE_SUFFIXES:
            r = await client.get(
                f"https://finance.yahoo.co.jp/quote/{code}.{suffix}"
            )
            if r.status_code == 404:
                continue
            if r.status_code != 200:
                last_error = RuntimeError(f"HTTP {r.status_code}")
                continue
            price, fields = parse_jp_page(r.text)
            if price is None and allow_no_price:
                return market, parse_stock_name(r.text, code), None, fields
            if price is None or price <= 0:
                raise RuntimeError("price not found in page")
            return market, parse_stock_name(r.text, code), price, fields
    if last_error is not None:
        raise last_error
    raise RuntimeError("銘柄が見つかりませんでした")
