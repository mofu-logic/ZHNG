"""EDINET書類CSVからの定性情報の抽出（Issue #541、#943、#973）。

財務系列抽出が取得する同じ有報CSVから、標準タグのテキスト
ブロック（配当政策・事業の内容・大株主・所有者別状況・経営
方針に加え、事業等のリスク、MD&A、サステナビリティ、
コーポレート・ガバナンス、関係会社、設備投資等の概要、
研究開発活動、重要な契約、後発事象、従業員の状況）と
構造化行（大株主、従業員、所有者別状況、研究開発費）を
取り出す純粋関数のみを置く。会社拡張タグには依存しない。
住所（AddressMajorShareholders）は抽出しない。

要素IDとコンテキストは #541 分を2026-12-19に4社の最新有報
CSVで、#943 分を2026-12-31に最新有報の標本60件で実物確認
した。テキストブロックのコンテキストは FilingDateInstant
（後発事象の注記だけ CurrentYearDuration）、大株主の構造化
行は CurrentYearInstant_No{順位}MajorShareholdersMember。
同じ要素IDの接尾辞なし行は自己株式の行のため、大株主は
メンバー接尾辞の行だけを拾う。
"""

import re
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup, NavigableString

from app.edinet_detail_csv import parse_detail_tables
from app.edinet_financial_items import (
    EMPLOYEE_ELEMENTS,
    MAJOR_CUSTOMER_ELEMENTS,
    MAJOR_SHAREHOLDER_ELEMENTS,
    QUALITATIVE_ITEM_KEYS,
    QUALITATIVE_TEXT_ELEMENTS,
    RESEARCH_AND_DEVELOPMENT_ELEMENTS,
    SHAREHOLDING_CATEGORIES,
    SHAREHOLDING_CATEGORY_CONTEXT,
    SHAREHOLDING_UNIT_ELEMENTS,
    SUBSEQUENT_EVENTS_IFRS_ELEMENT,
)

_TEXT_ELEMENT_TO_ITEM = {
    element: item for item, element in QUALITATIVE_TEXT_ELEMENTS.items()}
_TEXT_ELEMENT_TO_ITEM[SUBSEQUENT_EVENTS_IFRS_ELEMENT] = \
    "subsequent_events"
_HOLDER_ELEMENT_TO_FIELD = {
    element: field
    for field, element in MAJOR_SHAREHOLDER_ELEMENTS.items()}
_HOLDER_UNITS = {"shares": "shares", "shareholding_ratio": "pure"}

# 従業員の構造化行（要素ID, コンテキスト）→（項目キー, 単位）。
_EMPLOYEE_BY_ROW = {
    (element, context): (field, unit)
    for field, (element, context, unit) in EMPLOYEE_ELEMENTS.items()}
_EMPLOYEE_INT_FIELDS = {
    "consolidated_number_of_employees",
    "nonconsolidated_number_of_employees",
    "average_annual_salary",
}

# 所有者別状況の構造化行の要素ID→（区分, 列）。割合の合計は
# 書類に無いため区分 total は単元だけを持つ。
_SHAREHOLDING_BY_ELEMENT = {}
for _category, _units, _percentage in SHAREHOLDING_CATEGORIES:
    _SHAREHOLDING_BY_ELEMENT[f"jpcrp_cor:{_units}"] = \
        (_category, "units")
    if _percentage is not None:
        _SHAREHOLDING_BY_ELEMENT[f"jpcrp_cor:{_percentage}"] = \
            (_category, "percentage")
_SHAREHOLDING_UNIT_BY_ELEMENT = {
    element: (field, unit)
    for field, (element, unit) in SHAREHOLDING_UNIT_ELEMENTS.items()}

# 研究開発費の候補要素ID→（優先順位, 出所）。当期の連結行
# （メンバーなし）だけを拾い、セグメント別行は除く。
_RD_BY_ELEMENT = {
    element: (rank, source)
    for rank, (source, element)
    in enumerate(RESEARCH_AND_DEVELOPMENT_ELEMENTS)}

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


def _empty_result():
    result = {item: None for item in QUALITATIVE_ITEM_KEYS}
    result["major_shareholders_text"] = None
    result["major_shareholders"] = []
    result["employees_text"] = None
    result["employees"] = None
    result["shareholding_by_category_structured"] = None
    # 明細表（#973）。構造化行は edinet_detail_csv が担う。
    result["policy_shareholdings"] = None
    result["directors_remuneration_text"] = None
    result["directors_remuneration"] = None
    result["audit_fees"] = None
    result["major_customers_structured"] = None
    result["ghg_emissions"] = None
    result["absent_items"] = list(QUALITATIVE_ITEM_KEYS)
    return result


def parse_qualitative(rows, family):
    """書類CSVの行列から定性情報を抽出する純粋関数。

    半期報告書（family が interim）では全項目を行なしにする。
    会計基準によらず（日本基準・IFRS・米国基準とも）有報からは
    抽出する。行があって正規化後に空の文面は None とし、
    absent_items には入れない（行なしと区別する）。大株主・
    従業員・所有者別状況は文面・構造化行のどちらか一方でも
    あれば行ありとする。同一項目で値の食い違う重複は失敗
    させる（従業員数の経営指標等の表と従業員の状況の同値
    重複は排除する）。
    """
    result = _empty_result()
    if family == "interim":
        return result
    texts = {}
    holders = {}
    employees = {}
    shareholding = {}
    shareholding_units = {}
    research = {}
    major_customers = {}
    for row in rows:
        element, context, unit, value = row[0], row[2], row[6], row[8]
        if element in _TEXT_ELEMENT_TO_ITEM \
                and context in _TEXT_CONTEXTS:
            item = _TEXT_ELEMENT_TO_ITEM[element]
            _put_unique(texts, item, _normalize_text(value), element)
        elif element in MAJOR_CUSTOMER_ELEMENTS:
            _collect_major_customer(
                major_customers, element, context, value)
        elif element in _HOLDER_ELEMENT_TO_FIELD:
            _collect_holder(holders, element, context, unit, value)
        elif (element, context) in _EMPLOYEE_BY_ROW:
            field, expected_unit = _EMPLOYEE_BY_ROW[(element, context)]
            if unit == expected_unit:
                _put_unique(
                    employees, field,
                    _parse_number(value, integer=(
                        field in _EMPLOYEE_INT_FIELDS)),
                    element)
        elif context == SHAREHOLDING_CATEGORY_CONTEXT and \
                element in _SHAREHOLDING_BY_ELEMENT:
            if unit == "pure":
                category, column = _SHAREHOLDING_BY_ELEMENT[element]
                _put_unique(
                    shareholding, (category, column),
                    _parse_number(
                        value, integer=(column == "units")),
                    element)
        elif context == SHAREHOLDING_CATEGORY_CONTEXT and \
                element in _SHAREHOLDING_UNIT_BY_ELEMENT:
            field, expected_unit = \
                _SHAREHOLDING_UNIT_BY_ELEMENT[element]
            if unit == expected_unit:
                _put_unique(
                    shareholding_units, field,
                    _parse_number(value, integer=True), element)
        elif element in _RD_BY_ELEMENT and unit == "JPY" and \
                context in ("CurrentYearDuration",
                            "CurrentYearDuration"
                            "_NonConsolidatedMember"):
            rank, source = _RD_BY_ELEMENT[element]
            # 単体行は連結行より後順位にする（単体書類の補完用）。
            if context.endswith("_NonConsolidatedMember"):
                rank += len(_RD_BY_ELEMENT)
            _put_unique(
                research, rank,
                {"amount": _parse_number(value, integer=True),
                 "source": source},
                element)
    present = set(texts)
    for item, text in texts.items():
        key = {"major_shareholders": "major_shareholders_text",
               "employees": "employees_text",
               "directors_remuneration":
                   "directors_remuneration_text"}.get(item, item)
        result[key] = text
    if major_customers:
        present.add("major_customers")
        result["major_customers"] = _major_customer_text(
            major_customers, "current")
        prior_text = _major_customer_text(major_customers, "prior")
        if prior_text is not None or "prior" in major_customers:
            result["major_customers_structured"] = {
                "prior_text": prior_text}
    detail = parse_detail_tables(rows, _normalize_text)
    for item, structured in detail.items():
        if structured is not None:
            present.add(item)
            result[item] = structured
    if holders:
        present.add("major_shareholders")
        result["major_shareholders"] = [
            {key: holders[rank][key] for key in (
                "rank", "name", "shares", "shareholding_ratio")}
            for rank in sorted(holders)]
    if employees:
        present.add("employees")
        result["employees"] = {
            field: employees.get(field) for field in EMPLOYEE_ELEMENTS}
    if shareholding or shareholding_units:
        present.add("shareholding_by_category")
        result["shareholding_by_category_structured"] = \
            _shareholding_structured(shareholding, shareholding_units)
    if research:
        present.add("research_and_development_expenses")
        result["research_and_development_expenses"] = \
            research[min(research)]
    result["absent_items"] = [
        item for item in QUALITATIVE_ITEM_KEYS if item not in present]
    return result


# 主要顧客情報のコンテキスト→（当期・前期, 連結・単体の順位）。
# 当期の連結文面を正とし、無ければ単体文面を使う（#973）。
_MAJOR_CUSTOMER_CONTEXTS = {
    "CurrentYearDuration": ("current", 0),
    "CurrentYearDuration_NonConsolidatedMember": ("current", 1),
    "Prior1YearDuration": ("prior", 0),
    "Prior1YearDuration_NonConsolidatedMember": ("prior", 1),
}


def _collect_major_customer(found, element, context, value):
    slot = _MAJOR_CUSTOMER_CONTEXTS.get(context)
    if slot is None:
        return
    period, rank = slot
    _put_unique(found.setdefault(period, {}), rank,
                _normalize_text(value), element)


def _major_customer_text(found, period):
    texts = found.get(period) or {}
    for rank in sorted(texts):
        return texts[rank]
    return None


def _collect_holder(holders, element, context, unit, value):
    match = _HOLDER_CONTEXT_RE.match(context)
    if match is None:
        return
    field = _HOLDER_ELEMENT_TO_FIELD[element]
    if field in _HOLDER_UNITS and unit != _HOLDER_UNITS[field]:
        return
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
        return
    holder.setdefault("_seen", set()).add(field)
    holder[field] = parsed


def _shareholding_structured(shareholding, units):
    categories = []
    for category, _units, _percentage in SHAREHOLDING_CATEGORIES:
        if (category, "units") not in shareholding and \
                (category, "percentage") not in shareholding:
            continue
        categories.append({
            "category": category,
            "units": shareholding.get((category, "units")),
            "percentage": shareholding.get(
                (category, "percentage")),
        })
    return {
        "unit_shares": units.get("unit_shares"),
        "shares_less_than_one_unit":
            units.get("shares_less_than_one_unit"),
        "categories": categories,
    }


def _parse_number(value, *, integer):
    """構造化行の数値。「－」は行ありの None として残す。"""
    text = value.strip()
    if text in ("－", "-", ""):
        return None
    try:
        number = Decimal(text.replace(",", ""))
    except InvalidOperation as e:
        raise ValueError("書類CSVの値が数値ではありません") from e
    if not number.is_finite():
        raise ValueError("書類CSVの値が数値ではありません")
    if integer and number == number.to_integral_value():
        return int(number)
    return float(number)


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
