"""EDINET書類CSVからの明細表の構造化行の抽出（Issue #973）。

#944段階1。財務系列抽出が取得する同じ有報CSVから、政策保有
株式・役員報酬（区分別）・監査報酬・GHG排出量の構造化行を
取り出す純粋関数のみを置く。文章ブロック（社外役員・借入金／
社債明細表・主要顧客情報・役員報酬の文面）は
edinet_qualitative_csv が担い、ここでは扱わない。

要素ID・コンテキスト・単位は2027-01-01に抽出済み銘柄の
最新有報40件で実物確認した。対応表の正は
edinet_financial_items。会社拡張タグへの依存は、役員報酬の
内訳（ローカル名をキーに保持）と区分メンバーキー（拡張
接頭辞を除く）に限る。受注高・受注残高と社外取締役比率は
構造化行が見つからなかったため持たない。
"""

import re
from decimal import Decimal, InvalidOperation

from app.edinet_financial_items import (
    AUDIT_FEE_ELEMENTS,
    GHG_ELEMENTS,
    POLICY_COMPANY_NAME_ELEMENTS,
    POLICY_DETAIL_FIELDS,
    POLICY_PURE_FIELDS,
    POLICY_SCOPES,
    POLICY_SUMMARY_FIELDS,
    REMUNERATION_BREAKDOWN_SUFFIXES,
    REMUNERATION_NUMBER_ELEMENT,
    REMUNERATION_TOTAL_ELEMENT,
)

_PREFIX = "jpcrp_cor:"

# 会社拡張接頭辞（jpcrp030000-asr_E99999-000 等）。区分
# メンバーキーからは除いて区分の同一性だけを残す
# （edinet_segment_csv と同じ扱い）。
_EXTENSION_PREFIX = re.compile(r"^[a-z]+\d+-[a-z]+_E\d+-\d+")

_DETAIL_CONTEXT_RE = re.compile(
    r"^(CurrentYearInstant|Prior1YearInstant)_Row(\d+)Member$")
_REMUNERATION_CONTEXT_RE = re.compile(
    r"^CurrentYearDuration_(.+Member)$")
_GHG_CONTEXT_RE = re.compile(
    r"^(CurrentYearDuration|Prior1YearDuration)"
    r"(_ConsolidatedAccountingGroupMember)?$")


def _policy_element_index():
    """要素ID→（種別, 対象範囲, 出力キー等の情報）の逆引き。"""
    index = {}
    for scope_key, scope in POLICY_SCOPES.items():
        for field, template, context, unit in POLICY_SUMMARY_FIELDS:
            index[_PREFIX + template.format(scope=scope)] = (
                "summary", scope_key, field, context, unit)
        for field, prior_field, template, unit in \
                POLICY_DETAIL_FIELDS:
            index[_PREFIX + template.format(scope=scope)] = (
                "detail", scope_key, (field, prior_field), None, unit)
        for field, prior_field, template, base, unit in \
                POLICY_PURE_FIELDS:
            contexts = {
                f"CurrentYear{base}": field,
                f"Prior1Year{base}": prior_field,
            }
            index[_PREFIX + template.format(scope=scope)] = (
                "pure", scope_key, contexts, None, unit)
    for key, element in POLICY_COMPANY_NAME_ELEMENTS.items():
        index[element] = ("company_name", key, None,
                          "CurrentYearInstant", "text")
    return index


_POLICY_BY_ELEMENT = _policy_element_index()
_AUDIT_BY_ELEMENT = {
    element: (group, target)
    for group, target, element in AUDIT_FEE_ELEMENTS}
_GHG_BY_ELEMENT = {
    element: field for field, element in GHG_ELEMENTS.items()}


def parse_detail_tables(rows, normalize_text):
    """書類CSVの行列から明細表の構造化行を抽出する純粋関数。

    形は {"policy_shareholdings": 構造化値または None,
    "directors_remuneration": {"categories": [...]} または None,
    "audit_fees": 構造化値または None,
    "ghg_emissions": 構造化値または None}。行が1つも無い項目は
    None にして、呼び出し側が absent_items で行なしと区別する。
    行あって「－」の値は None として残す。同一項目で値の
    食い違う重複は既存項目と同じく失敗させる。注記の文章
    ブロックだけ normalize_text で正規化する。
    """
    policy = _PolicyCollector(normalize_text)
    remuneration = {}
    audit = {}
    ghg = {}
    for row in rows:
        element, context, unit, value = row[0], row[2], row[6], row[8]
        if element in _POLICY_BY_ELEMENT:
            policy.add(element, context, unit, value)
        elif element in _AUDIT_BY_ELEMENT:
            _collect_audit(audit, element, context, unit, value)
        elif element in _GHG_BY_ELEMENT:
            _collect_ghg(ghg, element, context, unit, value)
        else:
            _collect_remuneration(
                remuneration, element, context, unit, value)
    return {
        "policy_shareholdings": policy.result(),
        "directors_remuneration": _remuneration_result(remuneration),
        "audit_fees": _audit_result(audit),
        "ghg_emissions": _ghg_result(ghg),
    }


class _PolicyCollector:
    """政策保有株式の要約・明細・純投資目的を集める。"""

    def __init__(self, normalize_text):
        self._normalize_text = normalize_text
        self._scopes = {
            scope_key: {"summary": {}, "details": {}, "pure": {}}
            for scope_key in POLICY_SCOPES}
        self._company_names = {}

    def add(self, element, context, unit, value):
        kind, scope_key, info, expected_context, expected_unit = \
            _POLICY_BY_ELEMENT[element]
        if kind == "company_name":
            if context == expected_context:
                _put_unique(
                    self._company_names, scope_key,
                    _parse_text(value), element)
            return
        scope = self._scopes[scope_key]
        if kind == "summary":
            if context != expected_context:
                return
            if expected_unit != "text" and unit != expected_unit:
                return
            _put_unique(
                scope["summary"], info,
                self._parse(value, expected_unit), element)
        elif kind == "pure":
            field = info.get(context)
            if field is None or unit != expected_unit:
                return
            _put_unique(
                scope["pure"], field,
                self._parse(value, expected_unit), element)
        else:
            self._add_detail(scope, info, element, context, unit,
                             value, expected_unit)

    def _add_detail(self, scope, info, element, context, unit,
                    value, expected_unit):
        match = _DETAIL_CONTEXT_RE.match(context)
        if match is None:
            return
        field, prior_field = info
        if match.group(1) == "Prior1YearInstant":
            if prior_field is None:
                return
            field = prior_field
        if expected_unit not in ("text", "text_block") \
                and unit != expected_unit:
            return
        rank = int(match.group(2))
        detail = scope["details"].setdefault(rank, {"rank": rank})
        parsed = self._parse(value, expected_unit)
        if field in detail and detail[field] != parsed:
            raise ValueError(
                "書類CSVに値の食い違う重複行があります"
                f"（{element}）")
        detail[field] = parsed

    def _parse(self, value, unit):
        if unit == "text":
            return _parse_text(value)
        if unit == "text_block":
            return self._normalize_text(value)
        return _parse_number(value, integer=True)

    def result(self):
        scopes = {}
        for scope_key in POLICY_SCOPES:
            scopes[scope_key] = self._scope_result(scope_key)
        second_name = self._company_names.get(
            "second_largest_holding_company_name")
        if all(scope is None for scope in scopes.values()) \
                and second_name is None:
            return None
        return {
            "reporting_company": scopes["reporting_company"],
            "largest_holding_company":
                scopes["largest_holding_company"],
            "second_largest_holding_company_name": second_name,
        }

    def _scope_result(self, scope_key):
        scope = self._scopes[scope_key]
        company_name = self._company_names.get(scope_key)
        if not scope["summary"] and not scope["details"] \
                and not scope["pure"] and company_name is None:
            return None
        result = {
            "summary": {
                field: scope["summary"].get(field)
                for field, *_ in POLICY_SUMMARY_FIELDS},
            "details": [
                self._detail_result(scope["details"][rank])
                for rank in sorted(scope["details"])],
            "pure_investment": {
                field: scope["pure"].get(field)
                for field in _pure_output_fields()},
        }
        if scope_key == "largest_holding_company":
            result["company_name"] = company_name
        return result

    @staticmethod
    def _detail_result(detail):
        result = {"rank": detail["rank"]}
        for field, prior_field, *_ in POLICY_DETAIL_FIELDS:
            result[field] = detail.get(field)
            if prior_field is not None:
                result[prior_field] = detail.get(prior_field)
        return result


def _pure_output_fields():
    fields = []
    for field, prior_field, *_ in POLICY_PURE_FIELDS:
        fields.append(field)
        if prior_field is not None:
            fields.append(prior_field)
    return fields


def _collect_remuneration(found, element, context, unit, value):
    """役員報酬の区分別行を集める。対象外の行は何もしない。"""
    match = _REMUNERATION_CONTEXT_RE.match(context)
    if match is None:
        return
    local = element.partition(":")[2]
    if local == REMUNERATION_TOTAL_ELEMENT:
        field, expected_unit = "total_amount", "JPY"
    elif local == REMUNERATION_NUMBER_ELEMENT:
        field, expected_unit = "number_of_officers", "pure"
    else:
        field = _breakdown_key(local)
        expected_unit = "JPY"
        if field is None:
            return
    if unit != expected_unit:
        return
    member_key = _EXTENSION_PREFIX.sub("", match.group(1))
    category = found.setdefault(member_key, {
        "member_key": member_key,
        "number_of_officers": None,
        "total_amount": None,
        "breakdown": {},
        "_seen": set(),
    })
    parsed = _parse_number(value, integer=True)
    if field in category["_seen"]:
        current = (category["breakdown"].get(field)
                   if field not in ("total_amount",
                                    "number_of_officers")
                   else category[field])
        if current != parsed:
            raise ValueError(
                "書類CSVに値の食い違う重複行があります"
                f"（{element}）")
        return
    category["_seen"].add(field)
    if field in ("total_amount", "number_of_officers"):
        category[field] = parsed
    else:
        category["breakdown"][field] = parsed


def _breakdown_key(local):
    """内訳要素のローカル名から接尾辞を除いたキーを返す。"""
    for suffix in REMUNERATION_BREAKDOWN_SUFFIXES:
        if local.endswith(suffix) and len(local) > len(suffix):
            return local[:-len(suffix)]
    return None


def _remuneration_result(found):
    if not found:
        return None
    categories = []
    for category in found.values():
        categories.append({
            "member_key": category["member_key"],
            "number_of_officers": category["number_of_officers"],
            "total_amount": category["total_amount"],
            "breakdown": category["breakdown"],
        })
    return {"categories": categories}


def _collect_audit(found, element, context, unit, value):
    period = {"CurrentYearDuration": "current",
              "Prior1YearDuration": "prior"}.get(context)
    if period is None or unit != "JPY":
        return
    group, target = _AUDIT_BY_ELEMENT[element]
    _put_unique(found, (period, group, target),
                _parse_number(value, integer=True), element)


def _audit_result(found):
    if not found:
        return None

    def group(period, name):
        return {
            target: found.get((period, name, target))
            for target in ("reporting_company",
                           "consolidated_subsidiaries", "total")}

    return {
        period: {
            "audit": group(period, "audit"),
            "non_audit": group(period, "non_audit"),
            "network_firms": {
                "audit": group(period, "network_audit"),
                "non_audit": group(period, "network_non_audit"),
            },
        }
        for period in ("current", "prior")}


def _collect_ghg(found, element, context, unit, value):
    match = _GHG_CONTEXT_RE.match(context)
    if match is None or unit != "tCO2e":
        return
    period = ("current" if match.group(1) == "CurrentYearDuration"
              else "prior")
    # 連結グループのメンバー付き行とメンバーなし行が併記される
    # 場合は、範囲が明示されたメンバー付き行を正とする。
    member_kind = "consolidated" if match.group(2) else "plain"
    field = _GHG_BY_ELEMENT[element]
    _put_unique(found, (period, field, member_kind),
                _parse_number(value, integer=False), element)


def _ghg_result(found):
    if not found:
        return None
    result = {}
    for period in ("current", "prior"):
        values = {}
        for field in GHG_ELEMENTS:
            key = (period, field, "consolidated")
            if key not in found:
                key = (period, field, "plain")
            values[field] = found.get(key)
        result[period] = values
    return result


def _parse_number(value, *, integer):
    """構造化行の数値。「－」は行ありの None として残す。

    整数値なら int、端数があれば float で保持する（株式数・
    人数の小数表記とGHG排出量の小数に対応する）。integer は
    呼び出し側で期待する形を示すための印。
    """
    text = value.strip()
    if text in ("－", "-", ""):
        return None
    try:
        number = Decimal(text.replace(",", ""))
    except InvalidOperation as e:
        raise ValueError("書類CSVの値が数値ではありません") from e
    if not number.is_finite():
        raise ValueError("書類CSVの値が数値ではありません")
    if number == number.to_integral_value():
        return int(number)
    return float(number)


def _parse_text(value):
    text = value.strip()
    if text in ("－", "-", ""):
        return None
    return text


def _put_unique(found, key, parsed, element):
    if key in found and found[key] != parsed:
        raise ValueError(
            f"書類CSVに値の食い違う重複行があります（{element}）")
    found[key] = parsed
