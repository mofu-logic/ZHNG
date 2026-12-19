"""EDINET書類CSVからの定性情報4件の抽出（Issue #541）。

財務系列抽出が取得する同じ有報CSVから、標準タグ（jpcrp_cor）の
テキストブロック（配当政策・事業の内容・大株主・所有者別状況・
経営方針）と大株主の構造化行（名称・所有株式数・割合）を取り出す
純粋関数のみを置く。会社拡張タグには依存しない。住所
（AddressMajorShareholders）は文脈に不要なため抽出しない。

要素IDとコンテキストは2026-12-19に7595・9432・8306・7203の
最新有報CSVで実物確認した。テキストブロックのコンテキストは
FilingDateInstant、大株主の構造化行は
CurrentYearInstant_No{順位}MajorShareholdersMember で、株式数と
割合の要素IDは NumberOfSharesHeld（単位 shares）と
ShareholdingRatio（単位 pure の小数）。同じ要素IDの接尾辞なし
行は自己株式の行のため、メンバー接尾辞の行だけを拾う。
"""

import re
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup, NavigableString

from app.edinet_financial_items import (
    MAJOR_SHAREHOLDER_ELEMENTS,
    QUALITATIVE_ITEM_KEYS,
    QUALITATIVE_TEXT_ELEMENTS,
)

_TEXT_ELEMENT_TO_ITEM = {
    element: item for item, element in QUALITATIVE_TEXT_ELEMENTS.items()}
_HOLDER_ELEMENT_TO_FIELD = {
    element: field
    for field, element in MAJOR_SHAREHOLDER_ELEMENTS.items()}
_HOLDER_UNITS = {"shares": "shares", "shareholding_ratio": "pure"}

# テキストブロックを受け付けるコンテキスト。当期と提出日時点
# だけとし、前期・セグメント別の行は拾わない。
_TEXT_CONTEXTS = {
    "CurrentYearDuration", "CurrentYearInstant", "FilingDateInstant"}

_HOLDER_CONTEXT_RE = re.compile(
    r"^CurrentYearInstant_(?:.*_)?No(\d+)MajorShareholdersMember$")

_BLOCK_TAGS = {
    "address", "article", "blockquote", "div", "dl", "fieldset",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "table", "ul",
}


def parse_qualitative(rows, family):
    """書類CSVの行列から定性情報4件を抽出する純粋関数。

    半期報告書（family が interim）では全項目を行なしにする。
    会計基準によらず（日本基準・IFRS・米国基準とも）有報からは
    抽出する。行があって正規化後に空の文面は None とし、
    absent_items には入れない（行なしと区別する）。大株主は
    文面・構造化行のどちらか一方でもあれば行ありとする。
    同一項目・同一順位で値の食い違う重複は失敗させる。
    """
    result = {
        "dividend_policy": None,
        "business_description": None,
        "major_shareholders_text": None,
        "major_shareholders": [],
        "shareholding_by_category": None,
        "business_policy": None,
        "absent_items": list(QUALITATIVE_ITEM_KEYS),
    }
    if family == "interim":
        return result
    texts = {}
    holders = {}
    for row in rows:
        element, context, unit, value = row[0], row[2], row[6], row[8]
        if element in _TEXT_ELEMENT_TO_ITEM \
                and context in _TEXT_CONTEXTS:
            item = _TEXT_ELEMENT_TO_ITEM[element]
            parsed = _normalize_text(value)
            _put_unique(texts, item, parsed, element)
        elif element in _HOLDER_ELEMENT_TO_FIELD:
            match = _HOLDER_CONTEXT_RE.match(context)
            if match is None:
                continue
            field = _HOLDER_ELEMENT_TO_FIELD[element]
            if field in _HOLDER_UNITS and unit != _HOLDER_UNITS[field]:
                continue
            rank = int(match.group(1))
            holder = holders.setdefault(rank, {
                "rank": rank, "name": None, "shares": None,
                "shareholding_ratio": None})
            parsed = _parse_holder_value(field, value)
            if field in holder.get("_seen", ()):
                if holder[field] != parsed:
                    raise ValueError(
                        "書類CSVに値の食い違う重複行があります"
                        f"（{element}）")
                continue
            holder.setdefault("_seen", set()).add(field)
            holder[field] = parsed
    present = set(texts)
    for item, text in texts.items():
        key = ("major_shareholders_text"
               if item == "major_shareholders" else item)
        result[key] = text
    if holders:
        present.add("major_shareholders")
        result["major_shareholders"] = [
            {key: holders[rank][key] for key in (
                "rank", "name", "shares", "shareholding_ratio")}
            for rank in sorted(holders)]
    result["absent_items"] = [
        item for item in QUALITATIVE_ITEM_KEYS if item not in present]
    return result


def _put_unique(found, key, parsed, element):
    if key in found and found[key] != parsed:
        raise ValueError(
            f"書類CSVに値の食い違う重複行があります（{element}）")
    found[key] = parsed


def _parse_holder_value(field, value):
    text = value.strip()
    if text in ("－", "-", ""):
        return None
    if field == "name":
        return text
    try:
        number = Decimal(text.replace(",", ""))
    except InvalidOperation as e:
        raise ValueError("書類CSVの値が数値ではありません") from e
    if not number.is_finite():
        raise ValueError("書類CSVの値が数値ではありません")
    if field == "shareholding_ratio":
        return float(number)
    # 株式数の小数表記は発行済株式総数と同じ扱い。整数値なら
    # int、端数があれば float で保持する。
    if number == number.to_integral_value():
        return int(number)
    return float(number)


def _normalize_text(value):
    """テキストブロックのHTML除去と空白正規化。

    script／style の中身は残さず、文字参照を復号し、段落・改行
    要素は改行として残し、表のセルは空白で区切る。連続する
    空白（全角空白・タブ含む）は半角空白1つに、3つ以上の連続
    改行は空行1つに正規化し、前後の空白を落とす。空になれば
    None（行ありの空文面）。
    """
    if value.strip() in ("－", "-", ""):
        return None
    soup = BeautifulSoup(value, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    parts = []
    _walk(soup, parts)
    text = "".join(parts)
    for space in ("　", "\xa0", "\t"):
        text = text.replace(space, " ")
    lines = [re.sub(r" +", " ", line).strip()
             for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text or None


def _walk(node, parts):
    for child in node.children:
        if isinstance(child, NavigableString):
            parts.append(str(child))
        elif child.name == "br":
            parts.append("\n")
        elif child.name in _BLOCK_TAGS:
            parts.append("\n\n")
            _walk(child, parts)
            parts.append("\n\n")
        elif child.name in ("td", "th"):
            _walk(child, parts)
            parts.append(" ")
        elif child.name == "tr":
            _walk(child, parts)
            parts.append("\n")
        else:
            _walk(child, parts)
