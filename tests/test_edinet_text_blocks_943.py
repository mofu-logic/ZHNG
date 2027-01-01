"""Issue #943: EDINET蓄積を文章ブロックまで広げる。

従業員・所有者別構造化・研究開発費・特別損益と文章ブロック
（事業等のリスク、MD&A、サステナビリティ、コーポレート・
ガバナンス、関係会社、設備投資等の概要、研究開発活動、
重要な契約、後発事象）を蓄積する。画面表示・AI文脈への
供給は範囲外で、蓄積だけでは文脈は変わらない。

要素ID・コンテキスト・単位は2026-12-31に最新有報の標本
60件（日本基準51件・IFRS9件）で実物確認した形に沿う。
"""
import csv
import io
from datetime import date, datetime

import pytest

from app import edinet_financial_items as items_module
from app.core.ai_edinet_financials import format_financial_series
from app.edinet_financial_csv import parse_financial_csv
from app.edinet_financial_items import EXTRACTION_MAPPING_VERSION
from test_edinet_financials_432 import (
    CURRENT_VALUES,
    PRIOR_VALUES,
    _annual_rows,
    _csv_row,
    _interim_rows,
)
from test_edinet_financials_ifrs_437 import (
    IFRS_PRIOR_VALUES,
    IFRS_VALUES,
    _ifrs_rows,
)

TEXT_ELEMENTS = {
    "business_risks": "jpcrp_cor:BusinessRisksTextBlock",
    "management_analysis": (
        "jpcrp_cor:ManagementAnalysisOfFinancialPosition"
        "OperatingResultsAndCashFlowsTextBlock"),
    "sustainability": (
        "jpcrp_cor:DisclosureOfSustainabilityRelated"
        "FinancialInformationTextBlock"),
    "corporate_governance":
        "jpcrp_cor:OverviewOfCorporateGovernanceTextBlock",
    "affiliated_entities":
        "jpcrp_cor:OverviewOfAffiliatedEntitiesTextBlock",
    "capital_expenditures_overview":
        "jpcrp_cor:OverviewOfCapitalExpendituresEtcTextBlock",
    "research_and_development_activities":
        "jpcrp_cor:ResearchAndDevelopmentActivitiesTextBlock",
    "critical_contracts": "jpcrp_cor:CriticalContractsTextBlock",
    "subsequent_events": (
        "jpcrp_cor:NotesSignificantEventsAfterReportingPeriod"
        "ConsolidatedFinancialStatementsTextBlock"),
    "subsequent_events_nonconsolidated": (
        "jpcrp_cor:NotesSignificantEventsAfterReportingPeriod"
        "FinancialStatementsTextBlock"),
    "employees": "jpcrp_cor:InformationAboutEmployeesTextBlock",
}


def _csv_bytes(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t",
                        lineterminator="\r\n")
    writer.writerow(["要素ID", "項目名", "コンテキストID", "相対年度",
                     "連結・個別", "期間・時点", "ユニットID", "単位",
                     "値"])
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-16")


def _text_row(key, value, *, context="FilingDateInstant",
              element=None):
    return _csv_row(element or TEXT_ELEMENTS[key], context, value,
                    basis="その他", relative="当期", kind="時点",
                    unit="-")


def _parse(rows):
    return parse_financial_csv(_csv_bytes(rows))


def _annual(extra=()):
    return _annual_rows(CURRENT_VALUES, PRIOR_VALUES) + list(extra)


def test_text_blocks_extracted_and_absent_distinguished():
    rows = _annual([
        _text_row("business_risks", "<p>リスクです。</p>"),
        _text_row("management_analysis", "<p>分析です。</p>"),
        _text_row("sustainability", "<p>取組です。</p>"),
        _text_row("corporate_governance", "<p>体制です。</p>"),
        _text_row("affiliated_entities", "<p>関係会社です。</p>"),
        _text_row("capital_expenditures_overview", "－"),
        _text_row("research_and_development_activities",
                  "<p>研究開発です。</p>"),
        _text_row("critical_contracts", "<p>契約です。</p>"),
        _text_row("subsequent_events", "<p>連結の後発事象です。</p>",
                  context="CurrentYearDuration"),
        _text_row("subsequent_events_nonconsolidated",
                  "<p>単体の後発事象です。</p>",
                  context="CurrentYearDuration"),
    ])
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["business_risks"] == "リスクです。"
    assert qualitative["management_analysis"] == "分析です。"
    assert qualitative["sustainability"] == "取組です。"
    assert qualitative["corporate_governance"] == "体制です。"
    assert qualitative["affiliated_entities"] == "関係会社です。"
    # 行あって「－」は値なしとして確定し、行なしと区別する。
    assert qualitative["capital_expenditures_overview"] is None
    assert "capital_expenditures_overview" not in \
        qualitative["absent_items"]
    assert qualitative["research_and_development_activities"] == \
        "研究開発です。"
    assert qualitative["critical_contracts"] == "契約です。"
    # 後発事象は連結・単体で文面が違うため混ぜない。
    assert qualitative["subsequent_events"] == "連結の後発事象です。"
    assert qualitative["subsequent_events_nonconsolidated"] == \
        "単体の後発事象です。"
    for key in TEXT_ELEMENTS:
        if key != "employees":
            assert key not in qualitative["absent_items"]


def test_text_blocks_absent_when_no_rows():
    qualitative = _parse(_annual())["qualitative"]
    for key in TEXT_ELEMENTS:
        assert key in qualitative["absent_items"]


def test_subsequent_events_ifrs_tag():
    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES) + [
        _csv_row(
            "jpigp_cor:NotesSubsequentEventsConsolidated"
            "FinancialStatementsIFRSTextBlock",
            "CurrentYearDuration", "<p>IFRSの後発事象です。</p>",
            basis="その他", relative="当期", kind="期間", unit="-"),
    ]
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["subsequent_events"] == "IFRSの後発事象です。"
    assert "subsequent_events" not in qualitative["absent_items"]


def test_interim_has_no_new_qualitative_items():
    rows = _interim_rows(CURRENT_VALUES, PRIOR_VALUES) + [
        _text_row("business_risks", "<p>リスクです。</p>"),
    ]
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["business_risks"] is None
    assert "business_risks" in qualitative["absent_items"]


def _employee_rows():
    nonconsol = "CurrentYearInstant_NonConsolidatedMember"
    return [
        _text_row("employees", "<p>従業員の状況です。</p>"),
        _csv_row("jpcrp_cor:NumberOfEmployees",
                 "CurrentYearInstant", 1200, basis="その他",
                 relative="当期", kind="時点", unit="pure"),
        # 経営指標等の表と従業員の状況の同値重複は排除する。
        _csv_row("jpcrp_cor:NumberOfEmployees",
                 "CurrentYearInstant", 1200, basis="その他",
                 relative="当期", kind="時点", unit="pure"),
        _csv_row("jpcrp_cor:NumberOfEmployees", nonconsol, 800,
                 basis="その他", relative="当期", kind="時点",
                 unit="pure"),
        # セグメント別行は拾わない。
        _csv_row("jpcrp_cor:NumberOfEmployees",
                 "CurrentYearInstant_ReportableSegmentsMember", 999,
                 basis="その他", relative="当期", kind="時点",
                 unit="pure"),
        _csv_row(
            "jpcrp_cor:AverageAgeYearsInformationAbout"
            "ReportingCompanyInformationAboutEmployees",
            nonconsol, "41.5", basis="その他", relative="当期",
            kind="時点", unit="pure"),
        _csv_row(
            "jpcrp_cor:AverageLengthOfServiceYearsInformation"
            "AboutReportingCompanyInformationAboutEmployees",
            nonconsol, "13.2", basis="その他", relative="当期",
            kind="時点", unit="pure"),
        _csv_row(
            "jpcrp_cor:AverageAnnualSalaryInformationAbout"
            "ReportingCompanyInformationAboutEmployees",
            nonconsol, 6_000_000, basis="その他", relative="当期",
            kind="時点", unit="JPY"),
        _csv_row(
            "jpcrp_cor:RatioOfFemaleEmployeesInManagerial"
            "PositionsMetricsOfReportingCompany",
            nonconsol, "0.12", basis="その他", relative="当期",
            kind="時点", unit="pure"),
        _csv_row(
            "jpcrp_cor:AllEmployeesDifferencesInWagesBetween"
            "MaleAndFemaleEmployeesMetricsOfReportingCompany",
            nonconsol, "0.75", basis="その他", relative="当期",
            kind="時点", unit="pure"),
    ]


def test_employees_structured_and_text():
    qualitative = _parse(_annual(_employee_rows()))["qualitative"]
    assert qualitative["employees_text"] == "従業員の状況です。"
    employees = qualitative["employees"]
    assert employees["consolidated_number_of_employees"] == 1200
    assert employees["nonconsolidated_number_of_employees"] == 800
    assert employees["average_age_years"] == 41.5
    assert employees["average_length_of_service_years"] == 13.2
    assert employees["average_annual_salary"] == 6_000_000
    assert employees["female_manager_ratio"] == 0.12
    assert employees["wage_gap_all_employees"] == 0.75
    assert "employees" not in qualitative["absent_items"]


def test_employees_conflicting_duplicate_fails():
    rows = _annual(_employee_rows() + [
        _csv_row("jpcrp_cor:NumberOfEmployees",
                 "CurrentYearInstant", 1300, basis="その他",
                 relative="当期", kind="時点", unit="pure"),
    ])
    with pytest.raises(ValueError):
        _parse(rows)


def test_shareholding_by_category_structured():
    context = "CurrentYearInstant_OrdinaryShareMember"
    rows = _annual([
        _csv_row(
            "jpcrp_cor:NumberOfSharesConstitutingOneUnit",
            context, 100, basis="その他", relative="当期",
            kind="時点", unit="shares"),
        _csv_row(
            "jpcrp_cor:NumberOfSharesHeldSharesLessThanOneUnit",
            context, 12345, basis="その他", relative="当期",
            kind="時点", unit="shares"),
        _csv_row(
            "jpcrp_cor:NumberOfSharesHeldNumberOfUnits"
            "FinancialInstitutions",
            context, 5000, basis="その他", relative="当期",
            kind="時点", unit="pure"),
        _csv_row(
            "jpcrp_cor:PercentageOfShareholdings"
            "FinancialInstitutions",
            context, "0.25", basis="その他", relative="当期",
            kind="時点", unit="pure"),
        _csv_row(
            "jpcrp_cor:NumberOfSharesHeldNumberOfUnits"
            "IndividualsAndOthers",
            context, 9000, basis="その他", relative="当期",
            kind="時点", unit="pure"),
        _csv_row(
            "jpcrp_cor:PercentageOfShareholdings"
            "IndividualsAndOthers",
            context, "－", basis="その他", relative="当期",
            kind="時点", unit="pure"),
        _csv_row(
            "jpcrp_cor:NumberOfSharesHeldNumberOfUnitsTotal",
            context, 20000, basis="その他", relative="当期",
            kind="時点", unit="pure"),
    ])
    qualitative = _parse(rows)["qualitative"]
    structured = qualitative["shareholding_by_category_structured"]
    assert structured["unit_shares"] == 100
    assert structured["shares_less_than_one_unit"] == 12345
    categories = {c["category"]: c
                  for c in structured["categories"]}
    assert categories["financial_institutions"] == {
        "category": "financial_institutions",
        "units": 5000, "percentage": 0.25}
    # 行あって「－」の割合は値なしとして残す。
    assert categories["individuals_and_others"]["percentage"] \
        is None
    assert categories["total"]["units"] == 20000
    assert "shareholding_by_category" not in \
        qualitative["absent_items"]


def test_research_and_development_expenses_priority():
    rows = _annual([
        _csv_row(
            "jpcrp_cor:ResearchAndDevelopmentExpenses"
            "ResearchAndDevelopmentActivities",
            "CurrentYearDuration", 3_000_000_000,
            relative="当期", kind="期間", unit="JPY"),
        # 販管費内の研究開発費は範囲が違うため使わない。
        _csv_row("jppfs_cor:ResearchAndDevelopmentExpensesSGA",
                 "CurrentYearDuration", 1_000_000_000,
                 relative="当期", kind="期間", unit="JPY"),
    ])
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["research_and_development_expenses"] == {
        "amount": 3_000_000_000, "source": "activities"}
    assert "research_and_development_expenses" not in \
        qualitative["absent_items"]


def test_research_and_development_expenses_fallback():
    rows = _annual([
        _csv_row(
            "jpcrp_cor:ResearchAndDevelopmentExpensesIncludedIn"
            "GeneralAndAdministrativeExpensesAndManufacturingCost"
            "ForCurrentPeriod",
            "CurrentYearDuration", 2_000_000_000,
            relative="当期", kind="期間", unit="JPY"),
    ])
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["research_and_development_expenses"] == {
        "amount": 2_000_000_000,
        "source": "included_in_general_and_administrative"
                  "_and_manufacturing"}


def test_extraordinary_income_and_loss_japanese():
    rows = _annual([
        _csv_row("jppfs_cor:ExtraordinaryIncome",
                 "CurrentYearDuration", 500_000_000,
                 relative="当期", kind="期間", unit="JPY"),
        _csv_row("jppfs_cor:ExtraordinaryLoss",
                 "CurrentYearDuration", 700_000_000,
                 relative="当期", kind="期間", unit="JPY"),
        _csv_row("jppfs_cor:ExtraordinaryIncome",
                 "Prior1YearDuration", 100_000_000,
                 relative="前期", kind="期間", unit="JPY"),
        _csv_row("jppfs_cor:ExtraordinaryLoss",
                 "Prior1YearDuration", "－",
                 relative="前期", kind="期間", unit="JPY"),
    ])
    result = _parse(rows)
    assert result["current"]["extraordinary_income"] == 500_000_000
    assert result["current"]["extraordinary_loss"] == 700_000_000
    assert result["prior"]["extraordinary_income"] == 100_000_000
    assert result["prior"]["extraordinary_loss"] is None
    assert "extraordinary_loss" not in result["prior_absent_items"]


def test_extraordinary_absent_for_ifrs():
    result = _parse(_ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES))
    assert result["current"]["extraordinary_income"] is None
    assert "extraordinary_income" in result["absent_items"]
    assert "extraordinary_loss" in result["absent_items"]


def test_mapping_version_raised():
    assert EXTRACTION_MAPPING_VERSION > 7


def test_new_items_not_supplied_by_default_to_ai_context():
    """文章ブロックは既定のAI文脈には出ない（供給は明示リスト）。

    特別損益の数値行は#950で供給するようになったため、ここでは
    既定の供給リストに無い文章ブロック（サステナビリティ）が
    既定では供給されず、AI相談用の拡張範囲（#993）を指定した
    ときだけ出ることを見る。
    """
    values = dict(CURRENT_VALUES)
    values["extraordinary_income"] = 500_000_000
    values["extraordinary_loss"] = 700_000_000
    result = {
        "status": "ok", "reason": None, "stock_code": "9999",
        "annual": [{
            "period_start": date(2025, 4, 1),
            "period_end": date(2026, 3, 31),
            "basis": "consolidated",
            "accounting_standard": "japanese",
            "values": values, "absent_items": [],
            "source": {
                "doc_id": "S100TEST1",
                "doc_description": "有価証券報告書",
                "submit_datetime": datetime(2026, 6, 25, 15, 0),
            },
        }],
        "interim": None,
        "qualitative_history": [{
            "item_key": "sustainability",
            "text": "文脈に出してはいけないサステナビリティ文面",
            "shareholders": [],
            "period_start": date(2025, 4, 1),
            "period_end": date(2026, 3, 31),
            "source": {
                "doc_id": "S100TEST1",
                "doc_description": "有価証券報告書",
                "submit_datetime": datetime(2026, 6, 25, 15, 0),
            },
        }],
        "job": None,
    }
    text = format_financial_series(result)
    assert "文脈に出してはいけないサステナビリティ文面" not in text
    assert "特別利益" in text
    assert "特別損失" in text
    consultation = getattr(
        items_module, "CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS",
        None)
    assert consultation is not None, (
        "相談用の拡張供給リストがありません（#993）")
    try:
        expanded = format_financial_series(
            result, qualitative_item_keys=consultation)
    except TypeError as e:
        raise AssertionError(
            "format_financial_series が qualitative_item_keys で"
            f"供給範囲を選べません（#993）: {e}")
    assert "文脈に出してはいけないサステナビリティ文面" in expanded


def test_research_and_development_expenses_nonconsolidated_row():
    """単体書類の研究開発費行（NonConsolidatedMember）も拾う。"""
    rows = _annual([
        _csv_row(
            "jpcrp_cor:ResearchAndDevelopmentExpensesIncludedIn"
            "GeneralAndAdministrativeExpensesAndManufacturingCost"
            "ForCurrentPeriod",
            "CurrentYearDuration_NonConsolidatedMember",
            1_500_000_000, basis="個別", relative="当期",
            kind="期間", unit="JPY"),
    ])
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["research_and_development_expenses"][
        "amount"] == 1_500_000_000
