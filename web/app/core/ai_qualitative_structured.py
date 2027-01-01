"""定性情報の構造化項目の文脈整形（Issue #993）。

従業員・研究開発費・政策保有株式・役員報酬・監査報酬・
GHG排出量の構造化値を、人が読める表・行で出す純粋関数を
置く。単位を明示し、値なしは「－」として0と断定しない。
内部キー名は見出し・ラベルに出さない（役員報酬の未知の
区分名・内訳名だけ、その旨を明示して原文を出す）。
"""

from decimal import Decimal

_MISSING = "－"


def _number(value):
    if value is None:
        return _MISSING
    return f"{Decimal(str(value)).normalize():,f}"


def _count(value, unit):
    if value is None:
        return _MISSING
    return f"{_number(value)}{unit}"


def _millions(value):
    """円の金額を百万円で出す。値なしは「－」。"""
    if value is None:
        return _MISSING
    millions = (Decimal(str(value)) / Decimal(1_000_000)).normalize()
    return f"{millions:,f}百万円"


def _yen(value):
    if value is None:
        return _MISSING
    return f"{_number(value)}円"


def _percent(ratio):
    if ratio is None:
        return _MISSING
    percent = (Decimal(str(ratio)) * 100).normalize()
    return f"{percent:,f}%"


def _text(value):
    if value is None or value == "":
        return _MISSING
    return str(value).replace("|", "｜").replace("\n", " ")


def _table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return lines


def _years_months(structured, years_key, months_key):
    years = structured.get(years_key)
    months = structured.get(months_key)
    if years is None and months is None:
        return _MISSING
    if years is None:
        return f"（年は－）{_count(months, 'か月')}"
    if months is None:
        return f"{_count(years, '年')}（月は－）"
    return f"{_count(years, '年')}{_count(months, 'か月')}"


def format_employees(structured):
    """従業員の構造化行を表で出す。"""
    rows = [
        ("従業員数（連結）", _count(
            structured.get("consolidated_number_of_employees"), "人")),
        ("従業員数（単体）", _count(
            structured.get("nonconsolidated_number_of_employees"),
            "人")),
        ("平均年齢（単体）", _years_months(
            structured, "average_age_years", "average_age_months")),
        ("平均勤続年数（単体）", _years_months(
            structured, "average_length_of_service_years",
            "average_length_of_service_months")),
        ("平均年間給与（単体）",
         _yen(structured.get("average_annual_salary"))),
        ("女性管理職比率（単体）",
         _percent(structured.get("female_manager_ratio"))),
        ("男女の賃金の差異（全体、単体）",
         _percent(structured.get("wage_gap_all_employees"))),
        ("男女の賃金の差異（正規雇用労働者、単体）",
         _percent(structured.get("wage_gap_regular_employees"))),
        ("男女の賃金の差異（非正規雇用労働者、単体）",
         _percent(structured.get("wage_gap_nonregular_employees"))),
    ]
    return _table(["項目", "値"], rows)


_RD_SOURCE_LABELS = {
    "activities": "研究開発活動の行",
    "included_in_general_and_administrative_and_manufacturing":
        "一般管理費及び当期製造費用に含まれる研究開発費の行",
}


def format_research_expenses(structured):
    """研究開発費を金額と出典区分（日本語）で出す。"""
    source = _RD_SOURCE_LABELS.get(
        structured.get("source"), "出典区分は不明です")
    return [f"研究開発費: {_millions(structured.get('amount'))}"
            f"（出典区分: {source}）"]


# 政策保有株式の自由文（保有目的・注記・増加理由など明細・
# 要約内の自由文）の1件あたりの上限（字）。切り捨て時は
# その旨を明示する。
_POLICY_TEXT_MAX_CHARS = 300


def _policy_text(value):
    text = _text(value)
    if len(text) <= _POLICY_TEXT_MAX_CHARS:
        return text
    return text[:_POLICY_TEXT_MAX_CHARS] + (
        f"（長いため先頭{_POLICY_TEXT_MAX_CHARS}字までで"
        "切り捨てています）")


_POLICY_CATEGORIES = (
    ("非上場株式", "not_listed"),
    ("非上場株式以外の株式", "other"),
)


def _policy_summary_lines(scope):
    summary = scope.get("summary") or {}
    rows = []
    for label, prefix in _POLICY_CATEGORIES:
        rows.append((
            label,
            _count(summary.get(f"{prefix}_issues"), "銘柄"),
            _millions(summary.get(f"{prefix}_carrying_amount")),
            _count(summary.get(f"{prefix}_increased_issues"),
                   "銘柄"),
            _millions(summary.get(f"{prefix}_acquisition_cost")),
            _count(summary.get(f"{prefix}_decreased_issues"),
                   "銘柄"),
            _millions(summary.get(f"{prefix}_sale_amount")),
            _policy_text(summary.get(f"{prefix}_increase_reason")),
        ))
    return ["純投資目的以外の保有状況（要約）"] + _table(
        ["区分", "銘柄数", "貸借対照表計上額", "増加銘柄数",
         "増加分の取得価額", "減少銘柄数", "減少分の売却価額",
         "増加理由"], rows)


def _policy_pure_lines(scope):
    pure = scope.get("pure_investment") or {}
    rows = []
    for label, prefix in _POLICY_CATEGORIES:
        rows.append((
            label,
            _count(pure.get(f"{prefix}_issues"), "銘柄"),
            _count(pure.get(f"prior_{prefix}_issues"), "銘柄"),
            _millions(pure.get(f"{prefix}_book_value")),
            _millions(pure.get(f"prior_{prefix}_book_value")),
            _millions(pure.get(f"{prefix}_dividends_received")),
            _millions(pure.get(f"{prefix}_gain_loss_on_sale")),
            _millions(pure.get(f"{prefix}_valuation_gain_loss")),
        ))
    return ["純投資目的の保有状況"] + _table(
        ["区分", "当期銘柄数", "前期銘柄数", "当期計上額",
         "前期計上額", "配当金", "売却損益", "評価損益"], rows)


def _policy_detail_lines(scope):
    details = scope.get("details") or []
    if not details:
        return ["特定投資株式の明細: －（明細行はありません）"]
    rows = [(
        _number(detail.get("rank")),
        _policy_text(detail.get("name")),
        _count(detail.get("shares"), "株"),
        _count(detail.get("prior_shares"), "株"),
        _millions(detail.get("book_value")),
        _millions(detail.get("prior_book_value")),
        _policy_text(detail.get("purpose")),
        _policy_text(detail.get("counterparty_holds_shares")),
        _policy_text(detail.get("footnote")),
    ) for detail in details[:10]]
    lines = ["特定投資株式の明細（上位10件まで）"] + _table(
        ["順位", "銘柄名", "所有株式数", "前期所有株式数",
         "貸借対照表計上額", "前期計上額", "保有目的",
         "相手方の自社株保有", "注記"], rows)
    if len(details) > 10:
        lines.append(
            f"ほか{len(details) - 10}件の明細は省略しています。")
    return lines


def _policy_scope_lines(heading, scope):
    if not scope:
        return [f"### {heading}", "",
                "この範囲の行は示されていません（－）。"]
    return [f"### {heading}", ""] \
        + _policy_summary_lines(scope) + [""] \
        + _policy_pure_lines(scope) + [""] \
        + _policy_detail_lines(scope)


def format_policy_shareholdings(structured):
    """政策保有株式を提出会社・最大保有会社ごとに表で出す。"""
    largest = structured.get("largest_holding_company") or {}
    largest_name = largest.get("company_name")
    largest_heading = "グループ内最大保有会社" + (
        f"（{_policy_text(largest_name)}）" if largest_name else "")
    lines = ["金額の単位は百万円です（値なしは「－」で、"
             "0と断定しません）。", ""]
    lines += _policy_scope_lines(
        "提出会社", structured.get("reporting_company"))
    lines += [""] + _policy_scope_lines(largest_heading, largest)
    second = structured.get("second_largest_holding_company_name")
    lines += ["", "グループ内2番目の保有会社: "
              + _policy_text(second)]
    return lines


_CATEGORY_LABELS = {
    "DirectorsExcludingOutsideDirectorsMember":
        "社外取締役を除く取締役",
    "OutsideDirectorsAndOtherOfficersMember": "社外役員",
    "DirectorsMember": "取締役",
    "OutsideDirectorsMember": "社外取締役",
    "CorporateAuditorsMember": "監査役",
    "OutsideCorporateAuditorsMember": "社外監査役",
    "DirectorsWhoAreAuditAndSupervisoryCommitteeMembersMember":
        "監査等委員である取締役",
    "DirectorsExcludingDirectorsWhoAreAuditAndSupervisory"
    "CommitteeMembersMember": "監査等委員である取締役を除く取締役",
    "OutsideDirectorsWhoAreAuditAndSupervisoryCommitteeMembers"
    "Member": "社外取締役（監査等委員）",
    "AuditAndSupervisoryBoardMembersMember": "監査等委員",
    "ExecutiveOfficersMember": "執行役員",
    "DirectorsAndOtherOfficersMember": "役員",
}

_BREAKDOWN_LABELS = {
    "BaseRemuneration": "基本報酬",
    "FixedRemuneration": "固定報酬",
    "PerformanceBasedRemuneration": "業績連動報酬",
    "PerformanceLinkedRemuneration": "業績連動報酬",
    "RestrictedStockCompensation": "譲渡制限付株式報酬",
    "StockCompensation": "株式報酬",
    "StockBasedCompensation": "株式報酬",
    "Bonus": "賞与",
    "RetirementBenefits": "退職慰労金",
    "MonetaryRemuneration": "金銭報酬",
    "NonMonetaryRemuneration": "非金銭報酬",
}


def _category_label(member_key):
    label = _CATEGORY_LABELS.get(member_key)
    if label is not None:
        return label
    return f"区分名（原文）: {_text(member_key)}"


def _breakdown_text(breakdown):
    parts = []
    for key, amount in (breakdown or {}).items():
        label = _BREAKDOWN_LABELS.get(key)
        if label is None:
            label = f"内訳名（原文）: {key}"
        parts.append(f"{label} {_millions(amount)}")
    return "、".join(parts) if parts else _MISSING


def format_directors_remuneration(structured):
    """役員報酬を区分別の表で出す。"""
    rows = [(
        _category_label(category.get("member_key")),
        _count(category.get("number_of_officers"), "人"),
        _millions(category.get("total_amount")),
        _breakdown_text(category.get("breakdown")),
    ) for category in structured.get("categories") or []]
    lines = ["金額の単位は百万円です（値なしは「－」で、"
             "0と断定しません）。"]
    lines += _table(["区分", "人数", "総額", "内訳"], rows)
    return lines


_AUDIT_ROWS = (
    ("監査報酬", ("audit",)),
    ("非監査報酬", ("non_audit",)),
    ("ネットワークファームの監査報酬",
     ("network_firms", "audit")),
    ("ネットワークファームの非監査報酬",
     ("network_firms", "non_audit")),
)


def _audit_group(period_data, path):
    group = period_data or {}
    for key in path:
        group = group.get(key) or {}
    return group


def format_audit_fees(structured):
    """監査報酬を当期・前期×区分の表で出す。"""
    rows = []
    for period_label, period_key in (("当期", "current"),
                                     ("前期", "prior")):
        for label, path in _AUDIT_ROWS:
            group = _audit_group(structured.get(period_key), path)
            rows.append((
                period_label, label,
                _millions(group.get("reporting_company")),
                _millions(group.get("consolidated_subsidiaries")),
                _millions(group.get("total")),
            ))
    lines = ["金額の単位は百万円です（値なしは「－」で、"
             "0と断定しません）。"]
    lines += _table(
        ["期間", "区分", "提出会社", "連結子会社", "合計"], rows)
    return lines


_GHG_ROWS = (
    ("Scope1", "scope1"),
    ("Scope2", "scope2"),
    ("Scope1+2合計", "scope1_and_2"),
    ("Scope3", "scope3"),
    ("Scope1+2+3合計", "scope1_2_and_3"),
)


def format_ghg_emissions(structured):
    """GHG排出量を当期・前期の表で出す（単位 tCO2e）。"""
    current = structured.get("current") or {}
    prior = structured.get("prior") or {}
    rows = [(
        label,
        _count(current.get(key), "tCO2e"),
        _count(prior.get(key), "tCO2e"),
    ) for label, key in _GHG_ROWS]
    return _table(["区分", "当期", "前期"], rows)
