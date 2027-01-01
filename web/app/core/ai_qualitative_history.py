"""有報の定性情報の文脈小節の整形（Issue #541、#951、#993）。

履歴（edinet_qualitative_history の get_cached_series 形）から、
項目ごとに最新有報（対象期間が最も新しく、同一期間では提出
日時が最も新しい書類）の分だけを日本語見出しの小節として
出典付きで出す純粋関数のみを置く。供給範囲は item_keys で
選び、既定（None）は従来7項目（スクリーニングの常時文脈）。
AI相談では27項目すべてを指定する。文章項目は項目ごとの
上限付き抜粋とし、切り捨て時はその旨を明示する。構造化
項目の整形は ai_qualitative_structured が担う。最新有報に
無い項目は古い書類で補わず対象外と明示し、履歴自体が無い
項目は対象外と断定せず不足として明示する。どちらも推測で
補わない旨を含む。
"""

from datetime import date, datetime
from decimal import Decimal

from app.core.ai_qualitative_structured import (
    format_audit_fees,
    format_directors_remuneration,
    format_employees,
    format_ghg_emissions,
    format_policy_shareholdings,
    format_research_expenses,
)
from app.edinet_financial_items import SUPPLIED_QUALITATIVE_ITEM_KEYS

# 長い文面の長さ上限（字）。経営方針・事業等のリスク・MD&Aは
# 4,000字（#951）。その他の文章項目も項目ごとに上限を置き、
# 文脈の膨らみを抑える（#993。主要顧客は当期＋前期の合計
# 800字で、別途扱う）。大株主は構造化行が無い場合の文面
# フォールバックに上限が掛かる。
BUSINESS_POLICY_MAX_CHARS = 4000
_TEXT_MAX_CHARS = {
    "dividend_policy": 1200,
    "business_description": 2500,
    "major_shareholders": 1500,
    "shareholding_by_category": 800,
    "business_policy": BUSINESS_POLICY_MAX_CHARS,
    "business_risks": BUSINESS_POLICY_MAX_CHARS,
    "management_analysis": BUSINESS_POLICY_MAX_CHARS,
    "sustainability": 2000,
    "corporate_governance": 2000,
    "affiliated_entities": 1500,
    "capital_expenditures_overview": 800,
    "research_and_development_activities": 1500,
    "critical_contracts": 1200,
    "subsequent_events": 1200,
    "subsequent_events_nonconsolidated": 800,
    "employees": 1500,
    "directors_remuneration": 1200,
    "outside_directors": 1500,
    "borrowings_schedule": 1000,
    "borrowings_schedule_nonconsolidated": 600,
    "corporate_bonds_schedule": 800,
    "corporate_bonds_schedule_nonconsolidated": 600,
}
_MAJOR_CUSTOMERS_MAX_CHARS = 800

# 項目キー→利用者向けラベル。内部キー名を見出し・ラベルに
# そのまま出さない。
_ITEM_LABELS = {
    "dividend_policy": "配当政策",
    "business_description": "事業の内容",
    "major_shareholders": "大株主の状況",
    "shareholding_by_category": "所有者別状況",
    "business_policy": "経営方針",
    "business_risks": "事業等のリスク",
    "management_analysis": "MD&A",
    "sustainability": "サステナビリティ",
    "corporate_governance": "コーポレート・ガバナンス",
    "affiliated_entities": "関係会社の状況",
    "capital_expenditures_overview": "設備投資等の概要",
    "research_and_development_activities": "研究開発活動",
    "research_and_development_expenses": "研究開発費",
    "critical_contracts": "重要な契約",
    "subsequent_events": "後発事象（連結）",
    "subsequent_events_nonconsolidated": "後発事象（単体）",
    "employees": "従業員の状況",
    "policy_shareholdings": "政策保有株式",
    "directors_remuneration": "役員報酬",
    "audit_fees": "監査報酬",
    "outside_directors": "社外役員",
    "borrowings_schedule": "借入金明細（連結）",
    "borrowings_schedule_nonconsolidated": "借入金明細（単体）",
    "corporate_bonds_schedule": "社債明細（連結）",
    "corporate_bonds_schedule_nonconsolidated": "社債明細（単体）",
    "major_customers": "主要顧客",
    "ghg_emissions": "GHG排出量",
}

# 小節の並び。意味のまとまりごとに分け、研究開発（活動＋
# 費用）、後発事象（連結＋単体）、借入金・社債明細（借入金／
# 社債×連結／単体）は同じ小節にまとめ、区別は小節内の
# ラベルで明示する。
_SECTIONS = (
    ("## 配当政策", ("dividend_policy",)),
    ("## 事業の内容", ("business_description",)),
    ("## 大株主・所有者別状況",
     ("major_shareholders", "shareholding_by_category")),
    ("## 経営方針・中期計画", ("business_policy",)),
    ("## 事業等のリスク", ("business_risks",)),
    ("## 経営者による分析（MD&A）", ("management_analysis",)),
    ("## サステナビリティ", ("sustainability",)),
    ("## コーポレート・ガバナンス", ("corporate_governance",)),
    ("## 関係会社の状況", ("affiliated_entities",)),
    ("## 設備投資等の概要", ("capital_expenditures_overview",)),
    ("## 研究開発", ("research_and_development_activities",
                      "research_and_development_expenses")),
    ("## 重要な契約", ("critical_contracts",)),
    ("## 後発事象", ("subsequent_events",
                      "subsequent_events_nonconsolidated")),
    ("## 従業員", ("employees",)),
    ("## 政策保有株式", ("policy_shareholdings",)),
    ("## 役員報酬", ("directors_remuneration",)),
    ("## 監査報酬", ("audit_fees",)),
    ("## 社外役員", ("outside_directors",)),
    ("## 借入金・社債明細",
     ("borrowings_schedule",
      "borrowings_schedule_nonconsolidated",
      "corporate_bonds_schedule",
      "corporate_bonds_schedule_nonconsolidated")),
    ("## 主要顧客", ("major_customers",)),
    ("## GHG排出量", ("ghg_emissions",)),
)

_STRUCTURED_FORMATTERS = {
    "employees": format_employees,
    "research_and_development_expenses": format_research_expenses,
    "policy_shareholdings": format_policy_shareholdings,
    "directors_remuneration": format_directors_remuneration,
    "audit_fees": format_audit_fees,
    "ghg_emissions": format_ghg_emissions,
}

# 文面と構造化行の両方を持つ項目。どちらか一方でもあれば
# 対象外とはせず、ある分を出す。
_TEXT_AND_STRUCTURED = ("employees", "directors_remuneration")


def format_qualitative_history(history, item_keys=None):
    """定性情報の小節（見出し付きの行列）を返す純粋関数。

    item_keys が None の場合は従来7項目だけを出す。指定した
    場合は、その項目を含む小節だけを出す。
    """
    requested = tuple(
        SUPPLIED_QUALITATIVE_ITEM_KEYS if item_keys is None
        else item_keys)
    lines = []
    for heading, keys in _SECTIONS:
        selected = [key for key in keys if key in requested]
        if not selected:
            continue
        lines += ["", heading, ""]
        lines += _section_lines(history, selected)
    return lines


def _section_lines(history, keys):
    """小節の中身と出典行を返す。"""
    if not history:
        return [_missing_line(_ITEM_LABELS[key]) for key in keys]
    lines = []
    sources = []
    for key in keys:
        entry = _latest(history, key)
        if len(keys) > 1:
            lines += [f"### {_ITEM_LABELS[key]}", ""]
        lines += _item_lines(entry, key)
        lines.append("")
        if entry is not None:
            source = _source_line(entry)
            if source not in sources:
                sources.append(source)
    lines += sources
    return lines


def _item_lines(entry, item_key):
    """1項目分の中身（出典行を除く）を返す。"""
    label = _ITEM_LABELS[item_key]
    if entry is None:
        return [_missing_line(label)]
    if item_key == "major_shareholders":
        return _major_lines(entry)
    if item_key == "major_customers":
        return _major_customers_lines(entry)
    structured = entry.get("structured")
    formatter = _STRUCTURED_FORMATTERS.get(item_key)
    if item_key in _TEXT_AND_STRUCTURED:
        return _text_and_structured_lines(
            entry, item_key, formatter)
    if formatter is not None:
        if not structured:
            return [_absent_line(label)]
        return formatter(structured)
    if not entry.get("text"):
        return [_absent_line(label)]
    return _excerpt_lines(entry["text"], item_key)


def _text_and_structured_lines(entry, item_key, formatter):
    structured = entry.get("structured")
    lines = []
    if structured:
        lines += formatter(structured)
    if entry.get("text"):
        if lines:
            lines.append("")
        lines += _excerpt_lines(entry["text"], item_key)
    if not lines:
        return [_absent_line(_ITEM_LABELS[item_key])]
    return lines


def _excerpt_lines(text, item_key):
    """上限付き抜粋。切り捨て時はその旨と上限字数を明示する。"""
    limit = _TEXT_MAX_CHARS.get(item_key)
    if limit is None or len(text) <= limit:
        return [text]
    return [
        text[:limit],
        f"（{_ITEM_LABELS[item_key]}は長いため先頭{limit:,}字"
        "までで切り捨てています。）",
    ]


def _major_customers_lines(entry):
    """主要顧客は当期文面＋前期文面を合計上限で出す。"""
    current = entry.get("text") or ""
    prior = (entry.get("structured") or {}).get("prior_text") or ""
    if not current and not prior:
        return [_absent_line(_ITEM_LABELS["major_customers"])]
    limit = _MAJOR_CUSTOMERS_MAX_CHARS
    current_limit = min(
        len(current), limit - min(len(prior), limit // 2))
    prior_limit = min(len(prior), limit - current_limit)
    lines = ["### 当期", "",
             current[:current_limit] if current else "－",
             "", "### 前期", "",
             prior[:prior_limit] if prior else "－"]
    if len(current) > current_limit or len(prior) > prior_limit:
        lines.append(
            "（主要顧客は長いため当期・前期の合計で"
            f"先頭{limit:,}字までで切り捨てています。）")
    return lines


def _latest(history, item_key):
    """項目の最新有報分。無ければ None。"""
    entries = [entry for entry in history
               if entry.get("item_key") == item_key]
    if not entries:
        return None
    return max(entries, key=lambda entry: (
        entry.get("period_end") or date.min,
        _submit_key(entry)))


def _submit_key(entry):
    submit = (entry.get("source") or {}).get("submit_datetime")
    if isinstance(submit, datetime):
        return submit
    if isinstance(submit, date):
        return datetime(submit.year, submit.month, submit.day)
    return datetime.min


def _source_line(entry):
    source = entry.get("source") or {}
    submit = source.get("submit_datetime")
    if isinstance(submit, datetime):
        submit_text = submit.date().isoformat()
    elif submit:
        submit_text = submit.isoformat()
    else:
        submit_text = "不明"
    description = source.get("doc_description") or "有価証券報告書"
    return f"出典: {description}（提出日 {submit_text}）"


def _absent_line(label):
    return (f"{label}は最新有報に無いため対象外です。"
            "推測で補わないでください。")


def _missing_line(label):
    return (f"{label}のデータが不足しています。"
            "推測で補わないでください。")


def _major_lines(major):
    holders = sorted(major.get("shareholders") or [],
                     key=lambda holder: holder.get("rank") or 0)
    if holders:
        lines = ["| 順位 | 名称 | 所有株式数 | 割合 |",
                 "|---|---|---|---|"]
        for holder in holders[:10]:
            lines.append(
                f"| {holder.get('rank')} "
                f"| {_name_text(holder.get('name'))} "
                f"| {_shares_text(holder.get('shares'))} "
                f"| {_ratio_text(holder.get('shareholding_ratio'))} |")
        return lines
    if major.get("text"):
        return _excerpt_lines(major["text"], "major_shareholders")
    return [_absent_line(_ITEM_LABELS["major_shareholders"])]


def _name_text(name):
    if not name:
        return "－"
    return str(name).replace("|", "｜")


def _shares_text(shares):
    if shares is None:
        return "－"
    return f"{Decimal(str(shares)).normalize():,f}"


def _ratio_text(ratio):
    if ratio is None:
        return "－"
    return f"{ratio * 100:.2f}%"
