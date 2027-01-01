"""Issue #993: EDINET定性情報27項目をAI相談文脈へ供給する。

合意済み仕様:

- 定性情報27項目すべてを、最新有報分としてAI相談の文脈へ
  供給できるようにする。従来7項目（配当政策・事業の内容・
  大株主・所有者別状況・経営方針・事業等のリスク・MD&A）に
  残り20項目を加える。
- AIスクリーニングの常時文脈は従来7項目のまま。供給範囲は
  呼び出し側で選べる形にし、AI相談経路だけ拡張する。
  get_edinet_financial_series ツールは文脈に無い場合の補完用
  として拡張項目も取得でき、ツール定義・案内の列挙も実態に
  合わせる。
- 文章項目は項目ごとの上限付き抜粋とし、切り捨て時は
  「先頭N字までで切り捨てています」旨を明示する。
  経営方針・事業等のリスク・MD&Aの4,000字上限は変えない。
- 構造化項目は人が読める表・行で出し、単位を明示する。
  内部キー名を見出し・ラベルにそのまま出さない（未知の
  内訳名・区分名は、その旨を明示した場合だけ許す）。
  値なしは「－」等で示し、0と断定しない。
- 最新有報に無い項目は対象外、履歴自体が無い場合は不足と
  明示し、古い書類で補わない。出典（書類説明・提出日）を
  各小節に付ける。

本ファイルが固定する命名・引数の契約（実装担当への引き渡し）:

- ``SUPPLIED_QUALITATIVE_ITEM_KEYS`` は従来7項目の意味を保つ
  （既定＝スクリーニングの常時文脈）。
- 拡張側は ``CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS``
  （27項目すべて、``QUALITATIVE_ITEM_KEYS`` と同じ集合）。
- 供給範囲は ``qualitative_item_keys`` 引数で選ぶ。既定
  （None）は従来7項目。対象は
  ``format_qualitative_history(history, item_keys=...)``、
  ``format_financial_series(result, qualitative_item_keys=...)``、
  ``fetch_financial_series(code, qualitative_item_keys=...)``、
  ``get_cached_series(conn, code, qualitative_item_keys=...)``、
  ``append_context_values(..., qualitative_item_keys=...)``。
  ``append_context_values`` は指定時だけ edinet_fetcher へ
  同名引数で渡し、未指定時は従来どおり code だけを渡す
  （既存の差し替え境界を壊さないため）。
- 見出しは日本語で意味のまとまりごとに分ける。研究開発
  （活動＋費用）、後発事象（連結＋単体）、借入金・社債明細
  （借入金／社債×連結／単体）は同じ小節にまとめ、区別は
  小節内のラベルで明示する。

数値・文面はすべて架空・合成。実時刻・実ネットワークには
依存しない。
"""
import re
from contextlib import contextmanager
from datetime import date, datetime

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import edinet_financial_items as items_module
from app.core import ai_context, ai_edinet_financials, ai_screening
from app.core.ai_prompt import TOOL_CARD_GUIDANCE
from app.core.ai_qualitative_history import format_qualitative_history
from app.core.ai_tool_definitions import TOOL_DEFINITIONS
from app.edinet_financial_items import (
    EXTRACTION_MAPPING_VERSION,
    QUALITATIVE_ITEM_KEYS,
    SUPPLIED_QUALITATIVE_ITEM_KEYS,
)
from conftest import DB_AVAILABLE
from test_edinet_financials_432 import (
    _analysis_test_db_url,
    _ensure_analysis_test_db,
    _seed_document,
)

LEGACY_KEYS = (
    "dividend_policy", "business_description", "major_shareholders",
    "shareholding_by_category", "business_policy", "business_risks",
    "management_analysis",
)
EXPANDED_KEYS = (
    "sustainability", "corporate_governance", "affiliated_entities",
    "capital_expenditures_overview",
    "research_and_development_activities", "critical_contracts",
    "subsequent_events", "subsequent_events_nonconsolidated",
    "employees", "research_and_development_expenses",
    "policy_shareholdings", "directors_remuneration", "audit_fees",
    "outside_directors", "borrowings_schedule",
    "borrowings_schedule_nonconsolidated", "corporate_bonds_schedule",
    "corporate_bonds_schedule_nonconsolidated", "major_customers",
    "ghg_emissions",
)
LEGACY_HEADINGS = (
    "## 配当政策", "## 事業の内容", "## 大株主・所有者別状況",
    "## 経営方針・中期計画", "## 事業等のリスク",
    "## 経営者による分析（MD&A）",
)
EXPANDED_HEADINGS = (
    "## サステナビリティ", "## コーポレート・ガバナンス",
    "## 関係会社の状況", "## 設備投資等の概要", "## 研究開発",
    "## 重要な契約", "## 後発事象", "## 従業員",
    "## 政策保有株式", "## 役員報酬", "## 監査報酬",
    "## 社外役員", "## 借入金・社債明細", "## 主要顧客",
    "## GHG排出量",
)
ALL_HEADINGS = LEGACY_HEADINGS + EXPANDED_HEADINGS

# 文章項目の上限（字）。主要顧客は当期＋前期の合計。
TEXT_LIMITS = {
    "dividend_policy": 1200,
    "business_description": 2500,
    "shareholding_by_category": 800,
    "sustainability": 2000,
    "corporate_governance": 2000,
    "affiliated_entities": 1500,
    "capital_expenditures_overview": 800,
    "research_and_development_activities": 1500,
    "critical_contracts": 1200,
    "subsequent_events": 1200,
    "subsequent_events_nonconsolidated": 800,
    "employees": 1500,
    "outside_directors": 1500,
    "borrowings_schedule": 1000,
    "borrowings_schedule_nonconsolidated": 600,
    "corporate_bonds_schedule": 800,
    "corporate_bonds_schedule_nonconsolidated": 600,
    "directors_remuneration": 1200,
}


def _consultation_keys():
    keys = getattr(
        items_module, "CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS",
        None)
    assert keys is not None, (
        "edinet_financial_items に"
        " CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS がありません")
    return tuple(keys)


def _entry(key, text=None, *, structured=None, year=2026,
           submit=None, shareholders=None):
    return {
        "item_key": key, "text": text, "structured": structured,
        "shareholders": shareholders or [],
        "period_start": date(year - 1, 4, 1),
        "period_end": date(year, 3, 31),
        "source": {
            "doc_id": f"S100{year}",
            "doc_description": "有価証券報告書－第100期",
            "submit_datetime": submit or datetime(year, 6, 25, 15, 0),
        },
    }


def _employees_structured(**overrides):
    structured = {
        "consolidated_number_of_employees": 12345,
        "nonconsolidated_number_of_employees": 6789,
        "average_age_years": 41, "average_age_months": 6,
        "average_length_of_service_years": 13,
        "average_length_of_service_months": 3,
        "average_annual_salary": 6_500_000,
        "female_manager_ratio": 0.123,
        "wage_gap_all_employees": 0.75,
        "wage_gap_regular_employees": 0.80,
        "wage_gap_nonregular_employees": 0.65,
    }
    structured.update(overrides)
    return structured


def _policy_scope(company_name=None, detail_count=2):
    details = [{
        "rank": rank, "name": f"架空保有先{rank}株式会社",
        "shares": rank * 100_000, "prior_shares": rank * 90_000,
        "book_value": rank * 100_000_000,
        "prior_book_value": rank * 90_000_000,
        "purpose": "取引関係の維持・強化のため",
        "counterparty_holds_shares": "有", "footnote": None,
    } for rank in range(1, detail_count + 1)]
    scope = {
        "summary": {
            "not_listed_issues": 3, "other_issues": 10,
            "not_listed_carrying_amount": 1_000_000_000,
            "other_carrying_amount": 2_000_000_000,
            "not_listed_increased_issues": 1,
            "other_increased_issues": 2,
            "not_listed_acquisition_cost": 50_000_000,
            "other_acquisition_cost": 60_000_000,
            "not_listed_decreased_issues": 1,
            "other_decreased_issues": 0,
            "not_listed_sale_amount": 30_000_000,
            "other_sale_amount": None,
            "not_listed_increase_reason": "事業上の関係維持のため",
            "other_increase_reason": None,
        },
        "details": details,
        "pure_investment": {
            "not_listed_issues": 2, "prior_not_listed_issues": 1,
            "other_issues": 4, "prior_other_issues": 5,
            "not_listed_book_value": 400_000_000,
            "prior_not_listed_book_value": 350_000_000,
            "other_book_value": 500_000_000,
            "prior_other_book_value": 450_000_000,
            "not_listed_dividends_received": 10_000_000,
            "other_dividends_received": 20_000_000,
            "not_listed_gain_loss_on_sale": 5_000_000,
            "other_gain_loss_on_sale": -3_000_000,
            "not_listed_valuation_gain_loss": 7_000_000,
            "other_valuation_gain_loss": 8_000_000,
        },
    }
    if company_name is not None:
        scope["company_name"] = company_name
    return scope


def _policy_structured(detail_count=2):
    return {
        "reporting_company": _policy_scope(
            detail_count=detail_count),
        "largest_holding_company": _policy_scope(
            company_name="架空ホールディングス株式会社",
            detail_count=1),
        "second_largest_holding_company_name": "架空第二株式会社",
    }


def _remuneration_structured():
    return {"categories": [
        {"member_key": "DirectorsExcludingOutsideDirectorsMember",
         "number_of_officers": 5, "total_amount": 100_000_000,
         "breakdown": {"BaseRemuneration": 60_000_000,
                       "PerformanceBasedRemuneration": 30_000_000,
                       "RestrictedStockCompensation": 10_000_000}},
        {"member_key": "OutsideDirectorsAndOtherOfficersMember",
         "number_of_officers": 4, "total_amount": 20_000_000,
         "breakdown": {"FixedRemuneration": 20_000_000}},
    ]}


def _audit_structured():
    def group(base):
        return {"reporting_company": base,
                "consolidated_subsidiaries": base // 5,
                "total": base + base // 5}
    return {
        "current": {
            "audit": group(30_000_000),
            "non_audit": {"reporting_company": None,
                          "consolidated_subsidiaries": 1_000_000,
                          "total": 1_000_000},
            "network_firms": {"audit": group(2_000_000),
                              "non_audit": group(500_000)},
        },
        "prior": {
            "audit": group(28_000_000),
            "non_audit": group(900_000),
            "network_firms": {"audit": group(1_800_000),
                              "non_audit": group(400_000)},
        },
    }


def _ghg_structured():
    return {
        "current": {"scope1": 1200.5, "scope2": 800,
                    "scope1_and_2": 2000.5, "scope3": 5000,
                    "scope1_2_and_3": 7000.5},
        "prior": {"scope1": 1300, "scope2": None,
                  "scope1_and_2": 2100, "scope3": None,
                  "scope1_2_and_3": None},
    }


def _full_history(marker="新", *, year=2026):
    texts = {
        "dividend_policy": f"{marker}配当政策です。",
        "business_description": f"{marker}事業の内容です。",
        "major_shareholders": f"{marker}大株主の文面です。",
        "shareholding_by_category": f"{marker}所有者別状況です。",
        "business_policy": f"{marker}経営方針です。",
        "business_risks": f"{marker}事業等のリスクです。",
        "management_analysis": f"{marker}経営者による分析です。",
        "sustainability": f"{marker}サステナビリティです。",
        "corporate_governance": f"{marker}ガバナンスです。",
        "affiliated_entities": f"{marker}関係会社の状況です。",
        "capital_expenditures_overview": f"{marker}設備投資です。",
        "research_and_development_activities":
            f"{marker}研究開発活動です。",
        "critical_contracts": f"{marker}重要な契約です。",
        "subsequent_events": f"{marker}連結の後発事象です。",
        "subsequent_events_nonconsolidated":
            f"{marker}単体の後発事象です。",
        "employees": f"{marker}従業員の状況です。",
        "directors_remuneration": f"{marker}役員報酬の文面です。",
        "outside_directors": f"{marker}社外役員の状況です。",
        "borrowings_schedule": f"{marker}連結の借入金明細です。",
        "borrowings_schedule_nonconsolidated":
            f"{marker}単体の借入金明細です。",
        "corporate_bonds_schedule": f"{marker}連結の社債明細です。",
        "corporate_bonds_schedule_nonconsolidated":
            f"{marker}単体の社債明細です。",
        "major_customers": f"{marker}当期の主要顧客です。",
    }
    structured = {
        "employees": _employees_structured(),
        "research_and_development_expenses": {
            "amount": 3_000_000_000, "source": "activities"},
        "policy_shareholdings": _policy_structured(),
        "directors_remuneration": _remuneration_structured(),
        "audit_fees": _audit_structured(),
        "major_customers": {
            "prior_text": f"{marker}前期の主要顧客です。"},
        "ghg_emissions": _ghg_structured(),
    }
    holders = [{"rank": 1, "name": "架空信託銀行株式会社",
                "shares": 1_000_000, "shareholding_ratio": 0.1}]
    return [
        _entry(key, texts.get(key), structured=structured.get(key),
               year=year,
               shareholders=holders if key == "major_shareholders"
               else None)
        for key in QUALITATIVE_ITEM_KEYS]


def _format(history, item_keys="default"):
    if item_keys == "default":
        return "\n".join(format_qualitative_history(history))
    try:
        lines = format_qualitative_history(
            history, item_keys=item_keys)
    except TypeError as e:
        raise AssertionError(
            "format_qualitative_history が item_keys 引数で"
            f"供給範囲を選べません: {e}")
    return "\n".join(lines)


def _format_consultation(history):
    return _format(history, _consultation_keys())


def _section(text, heading):
    assert heading in text, f"{heading} の小節がありません"
    rest = text.split(heading, 1)[1]
    return rest.split("\n## ", 1)[0]


def _amount_shown(section, yen):
    """円そのままか百万円換算のどちらかで金額が出ている。"""
    millions = yen // 1_000_000
    return (f"{yen:,}円" in section or f"{yen:,}" in section
            or f"{millions:,}百万円" in section)


# ------------------------------------------------- 供給リストと線引き

def test_supplied_lists_legacy_and_consultation():
    """既定は従来7項目、相談用は27項目すべて。"""
    assert tuple(SUPPLIED_QUALITATIVE_ITEM_KEYS) == LEGACY_KEYS
    assert set(_consultation_keys()) == set(QUALITATIVE_ITEM_KEYS)
    assert len(_consultation_keys()) == 27
    assert set(LEGACY_KEYS) | set(EXPANDED_KEYS) == \
        set(QUALITATIVE_ITEM_KEYS)


def test_default_format_is_legacy_only():
    """既定（スクリーニング常時文脈）は従来小節だけ。"""
    text = _format(_full_history())
    for heading in LEGACY_HEADINGS:
        assert heading in text, heading
    for heading in EXPANDED_HEADINGS:
        assert heading not in text, heading
    assert "新サステナビリティです" not in text
    assert "架空保有先1株式会社" not in text


def test_consultation_format_has_all_sections_with_source():
    """相談範囲では27項目が日本語見出しの小節で出典付きで出る。"""
    text = _format_consultation(_full_history())
    for heading in ALL_HEADINGS:
        section = _section(text, heading)
        assert "有価証券報告書" in section, heading
        assert "2026-06-25" in section, heading
    for marker in (
            "新サステナビリティです", "新ガバナンスです",
            "新関係会社の状況です", "新設備投資です",
            "新研究開発活動です", "新重要な契約です",
            "新連結の後発事象です", "新単体の後発事象です",
            "新従業員の状況です", "新役員報酬の文面です",
            "新社外役員の状況です", "新連結の借入金明細です",
            "新単体の借入金明細です", "新連結の社債明細です",
            "新単体の社債明細です", "新当期の主要顧客です",
            "新前期の主要顧客です"):
        assert marker in text, marker
    # 内部キー名を見出し・ラベルに出さない。
    for key in QUALITATIVE_ITEM_KEYS:
        assert key not in text, key
    assert "activities" not in text


def test_consultation_latest_only():
    """拡張項目も最新有報分だけを出し、古い書類で補わない。"""
    history = _full_history("旧", year=2025) + _full_history("新")
    text = _format_consultation(history)
    assert "旧サステナビリティです" not in text
    assert "旧連結の借入金明細です" not in text
    assert "新サステナビリティです" in \
        _section(text, "## サステナビリティ")


def test_subset_format_selects_only_requested():
    """供給範囲を絞れば、その項目の小節だけが出る。"""
    text = _format(_full_history(), ("sustainability", "ghg_emissions"))
    assert "## サステナビリティ" in text
    assert "## GHG排出量" in text
    assert "## 配当政策" not in text
    assert "## 政策保有株式" not in text


# ------------------------------------------------- 文章の上限

@pytest.mark.parametrize(
    "key,limit", sorted(TEXT_LIMITS.items()))
def test_text_truncation_limits(key, limit):
    """文章項目は項目ごとの上限で切り、切り捨てを明示する。"""
    history = _full_history()
    for entry in history:
        if entry["item_key"] == key:
            entry["text"] = "鬱" * limit + "末尾マーカーです。"
    text = _format(history, (key,))
    assert "末尾マーカー" not in text
    assert text.count("鬱") == limit
    assert "切り捨て" in text
    assert f"{limit:,}" in text or str(limit) in text
    assert "先頭" in text


def test_text_within_limit_not_truncated():
    history = _full_history()
    for entry in history:
        if entry["item_key"] == "sustainability":
            entry["text"] = "鬱" * 2000
    text = _format(history, ("sustainability",))
    assert text.count("鬱") == 2000
    assert "切り捨て" not in text


def test_major_shareholders_text_fallback_truncation():
    """大株主の文面フォールバックも1,500字上限で切り捨てを明示する。"""
    history = [_entry(
        "major_shareholders", "鬱" * 1500 + "末尾マーカーです。")]
    text = _format(history, ("major_shareholders",))
    assert "末尾マーカー" not in text
    assert text.count("鬱") == 1500
    assert "切り捨て" in text
    assert "1,500" in text or "1500" in text
    assert "先頭" in text


def test_major_customers_total_limit_800():
    """主要顧客は当期＋前期の合計800字で切り捨てを明示する。"""
    history = [_entry(
        "major_customers", "鬱" * 500 + "当期末尾です。",
        structured={"prior_text": "鷹" * 500 + "前期末尾です。"})]
    text = _format(history, ("major_customers",))
    assert "切り捨て" in text
    assert "800" in text
    # 合計上限のため、当期・前期の両末尾は残らない。
    assert not ("当期末尾" in text and "前期末尾" in text)
    assert text.count("鬱") + text.count("鷹") <= 800


# ------------------------------------------------- 構造化項目

def test_employees_structured_and_text():
    section = _section(
        _format_consultation(_full_history()), "## 従業員")
    assert "連結" in section and "12,345" in section
    assert "単体" in section and "6,789" in section
    assert re.search(r"平均年齢.*41\s*年.*6\s*(か月|ヶ月|月)",
                     section)
    assert re.search(
        r"平均勤続年数.*13\s*年.*3\s*(か月|ヶ月|月)", section)
    assert "平均年間給与" in section
    assert _amount_shown(section, 6_500_000)
    assert "女性管理職比率" in section and "12.3%" in section
    assert "賃金" in section and "差異" in section
    for label, ratio in (("全体", "75"), ("正規", "80"),
                         ("非正規", "65")):
        assert label in section, label
        assert re.search(rf"{ratio}(\.0)?%", section), ratio
    assert "新従業員の状況です" in section


def test_employees_missing_values_not_zero():
    """値なしは「－」等で示し、0円・0%と断定しない。"""
    history = [_entry(
        "employees", None,
        structured=_employees_structured(
            average_annual_salary=None, female_manager_ratio=None,
            wage_gap_all_employees=None))]
    section = _section(_format(history, ("employees",)), "## 従業員")
    assert "12,345" in section
    assert "－" in section or "―" in section
    assert "0円" not in section
    # 80% のような値に含まれる 0% と区別し、単独の0%だけを禁じる。
    assert not re.search(r"(?<![0-9.])0(\.0)?%", section)
    # 構造化行があるため項目全体を対象外とはしない。
    assert "対象外" not in section


@pytest.mark.parametrize(
    "age_years,age_months,service_years,service_months,"
    "expected_age,expected_service",
    [
        (41, 6, 13, 3, "41年6か月", "13年3か月"),
        (None, 6, None, 3, "（年は－）6か月", "（年は－）3か月"),
        (41, None, 13, None, "41年（月は－）", "13年（月は－）"),
        (None, None, None, None, "－", "－"),
    ])
def test_employees_years_months_missing_combinations(
        age_years, age_months, service_years, service_months,
        expected_age, expected_service):
    """年・月の値なしの組み合わせで単位との対応が分かる形にする。

    年が値なしで月だけある場合に「－6か月」と負の月数のように
    読める表示にしない。
    """
    history = [_entry(
        "employees", None,
        structured=_employees_structured(
            average_age_years=age_years,
            average_age_months=age_months,
            average_length_of_service_years=service_years,
            average_length_of_service_months=service_months))]
    section = _section(_format(history, ("employees",)), "## 従業員")
    assert f"| 平均年齢（単体） | {expected_age} |" in section
    assert f"| 平均勤続年数（単体） | {expected_service} |" in section
    assert "－6か月" not in section
    assert "－3か月" not in section


def test_research_and_development_section():
    section = _section(
        _format_consultation(_full_history()), "## 研究開発")
    assert "新研究開発活動です" in section
    assert "研究開発費" in section
    assert _amount_shown(section, 3_000_000_000)
    assert "百万円" in section or "円" in section
    # 出典区分は日本語で示し、内部の source 値を出さない。
    assert "研究開発活動" in section
    assert "activities" not in section


def test_research_expenses_fallback_source_label():
    history = [_entry(
        "research_and_development_expenses", None,
        structured={
            "amount": 2_000_000_000,
            "source": "included_in_general_and_administrative"
                      "_and_manufacturing"})]
    section = _section(
        _format(history, ("research_and_development_expenses",)),
        "## 研究開発")
    assert _amount_shown(section, 2_000_000_000)
    assert "一般管理費" in section
    assert "製造費用" in section
    assert "included_in" not in section


def test_policy_shareholdings_section():
    section = _section(
        _format_consultation(_full_history()), "## 政策保有株式")
    assert "提出会社" in section
    assert "最大保有" in section
    assert "架空ホールディングス株式会社" in section
    assert "銘柄数" in section
    assert "貸借対照表計上額" in section
    assert _amount_shown(section, 1_000_000_000)
    assert _amount_shown(section, 2_000_000_000)
    assert "増加" in section and "減少" in section
    assert "事業上の関係維持のため" in section
    # 純投資目的は当期・前期と配当・売却損益・評価損益。
    assert "純投資" in section
    assert "当期" in section and "前期" in section
    assert "配当" in section
    assert "売却損益" in section
    assert "評価損益" in section
    assert _amount_shown(section, 400_000_000)
    assert _amount_shown(section, 350_000_000)
    # 明細は名称・株数・計上額・前期計上額・保有目的・
    # 相手方の自社株保有有無。
    assert "架空保有先1株式会社" in section
    assert "100,000" in section
    assert _amount_shown(section, 100_000_000)
    assert _amount_shown(section, 90_000_000)
    assert "取引関係の維持・強化のため" in section
    assert "有" in section
    assert "百万円" in section or "円" in section


def test_policy_details_top10_and_omission_count():
    history = [_entry(
        "policy_shareholdings", None,
        structured=_policy_structured(detail_count=12))]
    section = _section(
        _format(history, ("policy_shareholdings",)),
        "## 政策保有株式")
    assert "架空保有先10株式会社" in section
    assert "架空保有先11株式会社" not in section
    assert "架空保有先12株式会社" not in section
    # 省略した明細の件数を明示する。
    assert re.search(r"(省略|残り|ほか|他).{0,12}2\s*件", section) \
        or re.search(r"2\s*件.{0,12}(省略|表示していません)",
                     section)


def test_policy_shareholdings_free_text_truncation():
    """政策保有株式の自由文は1件300字上限で切り捨てを明示する。"""
    structured = _policy_structured()
    scope = structured["reporting_company"]
    scope["summary"]["not_listed_increase_reason"] = "龍" * 400
    scope["summary"]["other_increase_reason"] = "鳳" * 400
    detail = scope["details"][0]
    detail["name"] = "鮭" * 400
    detail["purpose"] = "鬱" * 400
    detail["counterparty_holds_shares"] = "亀" * 400
    detail["footnote"] = "鷹" * 400
    structured["largest_holding_company"]["company_name"] = "鯛" * 400
    structured["second_largest_holding_company_name"] = "鯨" * 400
    history = [_entry("policy_shareholdings", None,
                      structured=structured)]
    section = _section(
        _format(history, ("policy_shareholdings",)),
        "## 政策保有株式")
    for char in "龍鳳鮭鬱亀鷹鯛鯨":
        assert section.count(char) == 300, char
    assert "切り捨て" in section
    assert "300" in section


def test_directors_remuneration_section():
    section = _section(
        _format_consultation(_full_history()), "## 役員報酬")
    assert re.search(r"社外取締役を除く取締役", section)
    assert "社外役員" in section
    assert "DirectorsExcludingOutsideDirectorsMember" not in section
    assert "OutsideDirectorsAndOtherOfficersMember" not in section
    assert re.search(r"5\s*人", section)
    assert re.search(r"4\s*人", section)
    assert _amount_shown(section, 100_000_000)
    assert _amount_shown(section, 20_000_000)
    # 既知の内訳は日本語ラベル化する。
    assert "基本報酬" in section
    assert "業績連動" in section
    assert "固定報酬" in section
    assert "BaseRemuneration" not in section
    assert "新役員報酬の文面です" in section
    assert "百万円" in section or "円" in section


def test_remuneration_unknown_names_are_explicit():
    """未知の区分・内訳は、その旨を明示して出す。"""
    structured = {"categories": [{
        "member_key": "OutsideDirectors2Member",
        "number_of_officers": None, "total_amount": 5_000_000,
        "breakdown": {"CustomBonusXYZ": 5_000_000}}]}
    history = [_entry("directors_remuneration", None,
                      structured=structured)]
    section = _section(
        _format(history, ("directors_remuneration",)), "## 役員報酬")
    assert _amount_shown(section, 5_000_000)
    assert "－" in section or "―" in section
    if "OutsideDirectors2Member" in section:
        assert "区分名" in section
    if "CustomBonusXYZ" in section:
        assert "内訳名" in section


def test_audit_fees_section():
    section = _section(
        _format_consultation(_full_history()), "## 監査報酬")
    for label in ("当期", "前期", "監査", "非監査", "提出会社",
                  "連結子会社", "合計", "ネットワーク"):
        assert label in section, label
    assert _amount_shown(section, 30_000_000)
    assert _amount_shown(section, 28_000_000)
    assert _amount_shown(section, 2_000_000)
    # 当期・非監査・提出会社の値なしは0と断定しない。
    assert "－" in section or "―" in section
    assert "百万円" in section or "円" in section


def test_major_customers_current_and_prior():
    section = _section(
        _format_consultation(_full_history()), "## 主要顧客")
    assert "当期" in section and "新当期の主要顧客です" in section
    assert "前期" in section and "新前期の主要顧客です" in section


def test_ghg_emissions_section():
    section = _section(
        _format_consultation(_full_history()), "## GHG排出量")
    assert "tCO2e" in section
    assert "当期" in section and "前期" in section
    for scope in ("Scope1", "Scope2", "Scope3"):
        assert scope in section.replace(" ", ""), scope
    assert "1,200.5" in section or "1200.5" in section
    assert "2,000.5" in section or "2000.5" in section
    assert "5,000" in section
    assert "7,000.5" in section or "7000.5" in section
    # 前期の値なしは0と断定しない。
    assert "－" in section or "―" in section


def test_subsequent_and_borrowings_labels():
    text = _format_consultation(_full_history())
    subsequent = _section(text, "## 後発事象")
    assert "連結" in subsequent and "単体" in subsequent
    borrowings = _section(text, "## 借入金・社債明細")
    for label in ("借入金", "社債", "連結", "単体"):
        assert label in borrowings, label


# ------------------------------------------------- 対象外・不足

def test_expanded_absent_is_out_of_scope():
    """最新有報に無い拡張項目は古い書類で補わず対象外と明示。"""
    history = _full_history("旧", year=2025)
    history += [
        _entry(key, None, structured=None)
        for key in QUALITATIVE_ITEM_KEYS]
    text = _format_consultation(history)
    for heading in EXPANDED_HEADINGS:
        section = _section(text, heading)
        assert "対象外" in section, heading
        assert "推測" in section, heading
        assert "有価証券報告書" in section, heading
        assert "2026-06-25" in section, heading
    assert "旧サステナビリティです" not in text
    # まとめた小節でも項目ごとの区別が分かる。
    borrowings = _section(text, "## 借入金・社債明細")
    for label in ("借入金", "社債", "連結", "単体"):
        assert label in borrowings, label
    research = _section(text, "## 研究開発")
    assert "研究開発活動" in research
    assert "研究開発費" in research


def test_missing_history_consultation_is_insufficient():
    """履歴自体が無ければ相談範囲でも対象外と断定せず不足。"""
    for history in (None, []):
        text = _format_consultation(history)
        for heading in ALL_HEADINGS:
            section = _section(text, heading)
            assert "不足" in section, heading
            assert "対象外です" not in section, heading
            assert "推測" in section, heading


def test_partial_history_missing_item_is_insufficient():
    """一部の項目だけ履歴が無い場合は、その項目は不足。"""
    history = [_entry("sustainability", "サステナビリティです。")]
    text = _format_consultation(history)
    assert "サステナビリティです" in \
        _section(text, "## サステナビリティ")
    policy = _section(text, "## 政策保有株式")
    assert "不足" in policy
    assert "対象外です" not in policy


# ------------------------------------------------- 配線（相談／スクリーニング）

def _append(calls, **kwargs):
    def edinet_fetcher(code, **fetch_kwargs):
        calls.append((code, fetch_kwargs))
        return {"status": "ok", "stock_code": code,
                "text": "財務系列です。", "reason": None,
                "series": {"annual": [], "interim": None}}

    def jgb_fetcher(*args, **fetch_kwargs):
        return {"reference_date": date(2026, 12, 10),
                "yield_percent": 1.234,
                "source_url": "https://example.invalid/jgb.csv",
                "fallback": False}

    try:
        return ai_context.append_context_values(
            "## 基本情報", "9999", jgb_fetcher=jgb_fetcher,
            edinet_fetcher=edinet_fetcher,
            jquants_fetcher=lambda code, **fetch_kwargs: {
                "status": "missing", "text": "業績予想はありません。",
                "reason": "未蓄積", "forecast": None},
            **kwargs)
    except TypeError as e:
        raise AssertionError(
            "append_context_values が qualitative_item_keys で"
            f"供給範囲を選べません: {e}")


def test_append_context_values_passes_consultation_keys():
    calls = []
    _append(calls, qualitative_item_keys=_consultation_keys())
    assert calls and tuple(
        calls[0][1].get("qualitative_item_keys") or ()) == \
        _consultation_keys()


def test_append_context_values_default_is_legacy():
    calls = []
    _append(calls)
    passed = calls[0][1].get("qualitative_item_keys")
    assert passed is None or \
        tuple(passed) == tuple(SUPPLIED_QUALITATIVE_ITEM_KEYS)


class _FakeCursor:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConn:
    def execute(self, sql, params=None):
        if "ai_skills" in sql:
            return _FakeCursor({"id": 1, "markdown":
                                "---\nname: test-skill-993\n"
                                "description: テスト用\n---\n本文"})
        if "ai_connections" in sql:
            return _FakeCursor(
                {"id": 2, "name": "接続", "model": "model"})
        return _FakeCursor({"id": 3})

    def commit(self):
        pass


@contextmanager
def _fake_db():
    yield _FakeConn()


def test_consultation_route_requests_consultation_keys(monkeypatch):
    """AI相談経路だけが拡張範囲で文脈へ足す。"""
    from fastapi import BackgroundTasks

    from app.routes import ai_consultations as route

    calls = []
    monkeypatch.setattr(route, "db", _fake_db)
    monkeypatch.setattr(route, "stock_exists", lambda conn, code: True)
    monkeypatch.setattr(
        route, "build_context", lambda conn, code: "## 基本情報")
    monkeypatch.setattr(
        route, "collect_indicator_inputs", lambda conn, code: {})
    monkeypatch.setattr(
        route, "append_context_values",
        lambda context, code, **kwargs: calls.append(kwargs)
        or context)
    monkeypatch.setattr(
        route, "consultation_out", lambda row: {"id": row["id"]})
    monkeypatch.setattr(route, "emit_event", lambda *a, **k: None)
    route.api_ai_consultations_create(
        route.ConsultationIn(code="9999", skill_id=1,
                             connection_id=2, request="相談"),
        BackgroundTasks())
    assert calls
    assert tuple(calls[0].get("qualitative_item_keys") or ()) == \
        _consultation_keys()


def test_screening_requests_legacy_keys(monkeypatch):
    """スクリーニングの常時文脈は従来範囲のまま。"""
    calls = []
    monkeypatch.setattr(ai_screening, "db", _fake_db)
    monkeypatch.setattr(
        ai_screening, "build_context",
        lambda conn, code: "## 基本情報")
    monkeypatch.setattr(
        ai_screening, "collect_indicator_inputs",
        lambda conn, code: {})
    monkeypatch.setattr(
        ai_screening, "append_context_values",
        lambda context, code, **kwargs: calls.append(kwargs)
        or context)
    monkeypatch.setattr(
        ai_screening, "_post_chat", lambda *a, **k: {})
    monkeypatch.setattr(
        ai_screening, "_extract_answer",
        lambda body: "点数：1\n理由：確認")
    ai_screening._evaluate_stock(
        "9999", {"tools_enabled": False}, "評価", lambda: False)
    assert calls
    passed = calls[0].get("qualitative_item_keys")
    assert passed is None or \
        tuple(passed) == tuple(SUPPLIED_QUALITATIVE_ITEM_KEYS)


def test_fetch_financial_series_scope(monkeypatch):
    """取得入口は範囲を受け取り、整形まで同じ範囲で通す。"""
    calls = []

    def fake_get_cached_series(conn, code, **kwargs):
        calls.append(kwargs)
        return {"status": "ok", "stock_code": code, "annual": [],
                "interim": None,
                "qualitative_history": _full_history()}

    monkeypatch.setattr(
        ai_edinet_financials, "get_cached_series",
        fake_get_cached_series)

    class _Conn:
        def rollback(self):
            pass

        def close(self):
            pass

    try:
        result = ai_edinet_financials.fetch_financial_series(
            "9999", db=lambda: _Conn(),
            qualitative_item_keys=_consultation_keys())
    except TypeError as e:
        raise AssertionError(
            "fetch_financial_series が qualitative_item_keys で"
            f"供給範囲を選べません: {e}")
    assert tuple(calls[0].get("qualitative_item_keys") or ()) == \
        _consultation_keys()
    assert "## サステナビリティ" in result["text"]
    assert "## 政策保有株式" in result["text"]

    calls.clear()
    result = ai_edinet_financials.fetch_financial_series(
        "9999", db=lambda: _Conn())
    passed = calls[0].get("qualitative_item_keys")
    assert passed is None or \
        tuple(passed) == tuple(SUPPLIED_QUALITATIVE_ITEM_KEYS)
    assert "## サステナビリティ" not in result["text"]


def test_tool_requests_expanded_and_descriptions_match(monkeypatch):
    """ツールは拡張項目も取得でき、定義・案内の列挙が実態に合う。"""
    from app.core import ai_tool_runners

    calls = []

    def fake_fetch(code, **kwargs):
        calls.append((code, kwargs))
        return {"status": "ok", "stock_code": code,
                "text": "財務系列です。", "reason": None}

    monkeypatch.setattr(
        ai_tool_runners, "fetch_financial_series", fake_fetch)
    ai_tool_runners._run_edinet_financial_series(
        {"stock_code": "9999"}, None,
        emit_event=lambda *a, **k: None)
    assert tuple(calls[0][1].get("qualitative_item_keys") or ()) == \
        _consultation_keys()

    descriptions = [
        tool["function"]["description"] for tool in TOOL_DEFINITIONS
        if tool["function"]["name"] == "get_edinet_financial_series"]
    assert descriptions
    for label in ("サステナビリティ", "従業員", "政策保有株式",
                  "監査報酬", "GHG", "最新有報分"):
        assert label in descriptions[0], label
        assert label in TOOL_CARD_GUIDANCE, label


# ------------------------------------------------- store の読み出し

@pytest.fixture()
def analysis_db():
    if not DB_AVAILABLE:
        pytest.skip(
            "test database not available (set TEST_DATABASE_URL)")
    _ensure_analysis_test_db()
    conn = psycopg.connect(
        _analysis_test_db_url(), row_factory=dict_row)
    try:
        from app import edinet_index
        edinet_index.ensure_schema(conn)
        conn.commit()
    except Exception:
        conn.rollback()
    existing = {
        row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'").fetchall()
    }
    for table in ("edinet_documents", "edinet_index_progress",
                  "edinet_financial_series",
                  "edinet_financial_extractions",
                  "edinet_financial_jobs",
                  "edinet_qualitative_history"):
        if table in existing:
            conn.execute(
                f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    conn.commit()
    yield conn
    conn.close()


def test_get_cached_series_scope(analysis_db):
    """読み出しは既定で従来7項目、指定時は拡張項目も返す。"""
    from app import edinet_financials as module

    _seed_document(analysis_db, "S100TEST1")
    module.ensure_financial_schema(analysis_db)
    analysis_db.execute(
        "INSERT INTO edinet_financial_extractions"
        "(stock_code, status, reason, source_doc_ids,"
        " mapping_version) VALUES ('9999', 'ok', NULL, %s, %s)",
        (Jsonb(["S100TEST1"]), EXTRACTION_MAPPING_VERSION))
    for entry in _full_history():
        analysis_db.execute(
            "INSERT INTO edinet_qualitative_history"
            "(stock_code, item_key, source_doc_id,"
            " source_doc_description, source_submit_datetime,"
            " period_start, period_end, text_value,"
            " structured_value)"
            " VALUES ('9999', %s, 'S100TEST1',"
            " '有価証券報告書－第100期', %s, %s, %s, %s, %s)",
            (entry["item_key"], datetime(2026, 6, 25, 15, 0),
             entry["period_start"], entry["period_end"],
             entry["text"],
             Jsonb(entry["structured"])
             if entry["structured"] is not None else None))
    analysis_db.commit()

    default = module.get_cached_series(analysis_db, "9999")
    assert {e["item_key"] for e in default["qualitative_history"]} \
        == set(LEGACY_KEYS)
    try:
        expanded = module.get_cached_series(
            analysis_db, "9999",
            qualitative_item_keys=_consultation_keys())
    except TypeError as e:
        raise AssertionError(
            "get_cached_series が qualitative_item_keys で"
            f"供給範囲を選べません: {e}")
    assert {e["item_key"] for e in expanded["qualitative_history"]} \
        == set(QUALITATIVE_ITEM_KEYS)
    subset = module.get_cached_series(
        analysis_db, "9999",
        qualitative_item_keys=("sustainability",))
    assert [e["item_key"] for e in subset["qualitative_history"]] \
        == ["sustainability"]
