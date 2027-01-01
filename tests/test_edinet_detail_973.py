"""Issue #973: EDINET蓄積の段階1（有報内の明細表）。

政策保有株式・役員報酬・監査報酬・社外役員・借入金／社債
明細表・主要顧客情報・GHG排出量を、既存の定性情報履歴へ
蓄積する。画面表示は範囲外。AI文脈への供給は当時は範囲外
で、その後 Issue #993 でAI相談用に拡張し、既定（スクリー
ニング常時文脈）の供給リストは変えない形になった。
受注高・受注残高と社外取締役比率は構造化行が
標本で見つからなかったため作らない。

要素ID・コンテキスト・単位は2027-01-01に抽出済み銘柄の
最新有報40件で実物確認した形に沿う（値は見ていない）。
"""
import csv
import io
from datetime import date, datetime

import pytest

from app import edinet_financial_items as items_module
from app.edinet_financial_csv import parse_financial_csv
from app.edinet_financial_items import (
    EXTRACTION_MAPPING_VERSION,
    QUALITATIVE_ITEM_KEYS,
    SUPPLIED_QUALITATIVE_ITEM_KEYS,
)
from app.edinet_financial_periods import build_qualitative_snapshots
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

NEW_KEYS = (
    "policy_shareholdings",
    "directors_remuneration",
    "audit_fees",
    "outside_directors",
    "borrowings_schedule",
    "borrowings_schedule_nonconsolidated",
    "corporate_bonds_schedule",
    "corporate_bonds_schedule_nonconsolidated",
    "major_customers",
    "ghg_emissions",
)

RP = "ReportingCompany"
LH = "LargestHoldingCompany"


def _csv_bytes(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t",
                        lineterminator="\r\n")
    writer.writerow(["要素ID", "項目名", "コンテキストID", "相対年度",
                     "連結・個別", "期間・時点", "ユニットID", "単位",
                     "値"])
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-16")


def _row(element, context, value, unit="JPY"):
    return _csv_row(element, context, value, basis="その他",
                    relative="当期", kind="期間", unit=unit)


def _text(element, value, context="FilingDateInstant"):
    return _row(element, context, value, unit="-")


def _parse(rows):
    return parse_financial_csv(_csv_bytes(rows))["qualitative"]


def _annual(extra=()):
    return _annual_rows(CURRENT_VALUES, PRIOR_VALUES) + list(extra)


def test_new_keys_registered_default_not_supplied_and_version():
    # #993: 既定（スクリーニング常時文脈）には入れず、
    # AI相談用の拡張リストにだけ入れる。
    consultation = getattr(
        items_module, "CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS",
        ())
    for key in NEW_KEYS:
        assert key in QUALITATIVE_ITEM_KEYS
        assert key not in SUPPLIED_QUALITATIVE_ITEM_KEYS
        assert key in consultation, key
    assert len(QUALITATIVE_ITEM_KEYS) == 27
    assert EXTRACTION_MAPPING_VERSION == 12  # #976で版12へ


def test_detail_items_absent_when_no_rows():
    qualitative = _parse(_annual())
    for key in NEW_KEYS:
        assert key in qualitative["absent_items"]
    assert qualitative["policy_shareholdings"] is None
    assert qualitative["directors_remuneration"] is None
    assert qualitative["audit_fees"] is None
    assert qualitative["ghg_emissions"] is None


def _policy_rows():
    p = "jpcrp_cor:"
    other_purpose = (
        "SharesHeldForPurposesOtherThanPureInvestment")
    return [
        _row(f"{p}NumberOfIssuesSharesNotListedInvestment"
             f"{other_purpose}{RP}", "CurrentYearInstant", 3,
             unit="pure"),
        _row(f"{p}NumberOfIssuesSharesOtherThanThoseNotListed"
             f"Investment{other_purpose}{RP}",
             "CurrentYearInstant", 10, unit="pure"),
        _row(f"{p}CarryingAmountSharesNotListedInvestment"
             f"{other_purpose}{RP}", "CurrentYearInstant", 1000),
        _row(f"{p}CarryingAmountSharesOtherThanThoseNotListed"
             f"Investment{other_purpose}{RP}",
             "CurrentYearInstant", "－"),
        _row(f"{p}NumberOfIssuesWhoseNumberOfSharesIncreased"
             f"SharesNotListedInvestment{other_purpose}{RP}",
             "CurrentYearDuration", 1, unit="pure"),
        _row(f"{p}TotalAcquisitionCostForIncreasedSharesShares"
             f"NotListedInvestment{other_purpose}{RP}",
             "CurrentYearDuration", 50),
        _row(f"{p}ReasonForIncreaseInNumberOfSharesShares"
             f"NotListedInvestment{other_purpose}{RP}",
             "CurrentYearDuration", "事業上の関係維持のため",
             unit="-"),
        # 特定投資株式の明細（順位行）。銘柄名は架空のもの。
        _row(f"{p}NameOfSecuritiesDetailsOfSpecifiedInvestment"
             f"EquitySecuritiesHeldForPurposesOtherThanPure"
             f"Investment{RP}", "CurrentYearInstant_Row1Member",
             "架空商事株式会社", unit="-"),
        _row(f"{p}NumberOfSharesHeldDetailsOfSpecified"
             f"InvestmentEquitySecuritiesHeldForPurposesOther"
             f"ThanPureInvestment{RP}",
             "CurrentYearInstant_Row1Member", 2000, unit="shares"),
        _row(f"{p}NumberOfSharesHeldDetailsOfSpecified"
             f"InvestmentEquitySecuritiesHeldForPurposesOther"
             f"ThanPureInvestment{RP}",
             "Prior1YearInstant_Row1Member", 1500, unit="shares"),
        _row(f"{p}BookValueDetailsOfSpecifiedInvestmentEquity"
             f"SecuritiesHeldForPurposesOtherThanPureInvestment"
             f"{RP}", "CurrentYearInstant_Row1Member", 3000),
        _row(f"{p}BookValueDetailsOfSpecifiedInvestmentEquity"
             f"SecuritiesHeldForPurposesOtherThanPureInvestment"
             f"{RP}", "Prior1YearInstant_Row1Member", 2500),
        _row(f"{p}PurposeOfShareholdingOverviewOfBusiness"
             f"AllianceQuantitativeEffectsOfShareholdingAnd"
             f"ReasonForIncreaseInNumberOfSharesDetailsOf"
             f"SpecifiedInvestmentSharesHeldForPurposesOther"
             f"ThanPureInvestment{RP}",
             "CurrentYearInstant_Row1Member",
             "取引関係の維持・強化のため", unit="-"),
        _row(f"{p}WhetherIssuerOfAforementionedSharesHolds"
             f"ReportingCompanysSharesDetailsOfSpecified"
             f"InvestmentSharesHeldForPurposesOtherThanPure"
             f"Investment{RP}", "CurrentYearInstant_Row1Member",
             "有", unit="-"),
        _row(f"{p}FootnotesSpecifiedInvestmentSharesHeldFor"
             f"PurposesOtherThanPureInvestment{RP}TextBlock",
             "CurrentYearInstant_Row1Member",
             "<p>明細の注記です。</p>", unit="-"),
        # 純投資目的。
        _row(f"{p}NumberOfIssuesSharesNotListedInvestment"
             f"SharesHeldForPureInvestment{RP}",
             "CurrentYearInstant", 2, unit="pure"),
        _row(f"{p}BookValueEquitySecuritiesNotListedInvestment"
             f"EquitySecuritiesHeldForPureInvestment{RP}",
             "CurrentYearInstant", 400),
        _row(f"{p}BookValueEquitySecuritiesNotListedInvestment"
             f"EquitySecuritiesHeldForPureInvestment{RP}",
             "Prior1YearInstant", 350),
        _row(f"{p}TotalOfDividendsReceivedEquitySecuritiesNot"
             f"ListedInvestmentEquitySecuritiesHeldForPure"
             f"Investment{RP}", "CurrentYearDuration", 10),
        # グループ内最大保有会社。
        _row(f"{p}NameOfGroupCompanyHoldingLargestAmountOf"
             f"InvestmentSharesInGroup", "CurrentYearInstant",
             "架空ホールディングス株式会社", unit="-"),
        _row(f"{p}NameOfSecuritiesDetailsOfSpecifiedInvestment"
             f"EquitySecuritiesHeldForPurposesOtherThanPure"
             f"Investment{LH}", "CurrentYearInstant_Row1Member",
             "架空工業株式会社", unit="-"),
        _row(f"{p}BookValueDetailsOfSpecifiedInvestmentEquity"
             f"SecuritiesHeldForPurposesOtherThanPureInvestment"
             f"{LH}", "CurrentYearInstant_Row1Member", 9000),
    ]


def test_policy_shareholdings_extracted():
    qualitative = _parse(_annual(_policy_rows()))
    assert "policy_shareholdings" not in qualitative["absent_items"]
    policy = qualitative["policy_shareholdings"]
    reporting = policy["reporting_company"]
    summary = reporting["summary"]
    assert summary["not_listed_issues"] == 3
    assert summary["other_issues"] == 10
    assert summary["not_listed_carrying_amount"] == 1000
    # 行あって「－」は値なしとして残し、行なしと区別する。
    assert summary["other_carrying_amount"] is None
    assert summary["not_listed_increased_issues"] == 1
    assert summary["not_listed_acquisition_cost"] == 50
    assert summary["not_listed_increase_reason"] == \
        "事業上の関係維持のため"
    assert summary["other_increased_issues"] is None
    detail = reporting["details"][0]
    assert detail["rank"] == 1
    assert detail["name"] == "架空商事株式会社"
    assert detail["shares"] == 2000
    assert detail["prior_shares"] == 1500
    assert detail["book_value"] == 3000
    assert detail["prior_book_value"] == 2500
    assert detail["purpose"] == "取引関係の維持・強化のため"
    assert detail["counterparty_holds_shares"] == "有"
    assert detail["footnote"] == "明細の注記です。"
    pure = reporting["pure_investment"]
    assert pure["not_listed_issues"] == 2
    assert pure["not_listed_book_value"] == 400
    assert pure["prior_not_listed_book_value"] == 350
    assert pure["not_listed_dividends_received"] == 10
    largest = policy["largest_holding_company"]
    assert largest["company_name"] == \
        "架空ホールディングス株式会社"
    assert largest["details"][0]["name"] == "架空工業株式会社"
    assert largest["details"][0]["book_value"] == 9000


def test_policy_shareholdings_duplicate_conflict_fails():
    rows = _policy_rows()
    rows.append(_row(
        "jpcrp_cor:CarryingAmountSharesNotListedInvestment"
        "SharesHeldForPurposesOtherThanPureInvestment"
        "ReportingCompany", "CurrentYearInstant", 9999))
    with pytest.raises(ValueError):
        _parse(_annual(rows))


def _remuneration_rows():
    p = "jpcrp_cor:"
    suffix = "RemunerationEtcByCategoryOfDirectorsAndOtherOfficers"
    member = "CurrentYearDuration_DirectorsExcludingOutsideDirectorsMember"
    outside = "CurrentYearDuration_OutsideDirectorsAndOtherOfficersMember"
    return [
        _text(f"{p}RemunerationForDirectorsAndOtherOfficersTextBlock",
              "<p>役員報酬の内容です。</p>"),
        _row(f"{p}NumberOfDirectorsAndOtherOfficers{suffix}",
             member, 5, unit="pure"),
        _row(f"{p}TotalAmountOfRemunerationEtc{suffix}",
             member, 100_000_000),
        _row(f"{p}BaseRemuneration{suffix}", member, 60_000_000),
        _row(f"{p}PerformanceBasedRemuneration"
             "RemunerationByCategoryOfDirectorsAndOtherOfficers",
             member, 30_000_000),
        # 会社拡張タグの内訳もローカル名で受ける。
        _row("jpcrp030000-asr_E99999-000:RestrictedStockCompensation"
             "RemunerationByCategoryOfDirectorsAndOtherOfficers",
             member, 10_000_000),
        _row(f"{p}NumberOfDirectorsAndOtherOfficers{suffix}",
             outside, 4, unit="pure"),
        _row(f"{p}TotalAmountOfRemunerationEtc{suffix}",
             outside, 20_000_000),
        _row(f"{p}FixedRemuneration"
             "RemunerationByCategoryOfDirectorsAndOtherOfficers",
             outside, 20_000_000),
        # 拡張メンバーは接頭辞を除いたキーで持つ。
        _row(f"{p}TotalAmountOfRemunerationEtc{suffix}",
             "CurrentYearDuration_jpcrp030000-asr_E99999-000"
             "OutsideDirectors2Member", 5_000_000),
    ]


def test_directors_remuneration_extracted():
    qualitative = _parse(_annual(_remuneration_rows()))
    assert "directors_remuneration" not in \
        qualitative["absent_items"]
    assert qualitative["directors_remuneration_text"] == \
        "役員報酬の内容です。"
    categories = qualitative["directors_remuneration"]["categories"]
    assert [c["member_key"] for c in categories] == [
        "DirectorsExcludingOutsideDirectorsMember",
        "OutsideDirectorsAndOtherOfficersMember",
        "OutsideDirectors2Member",
    ]
    first = categories[0]
    assert first["number_of_officers"] == 5
    assert first["total_amount"] == 100_000_000
    assert first["breakdown"] == {
        "BaseRemuneration": 60_000_000,
        "PerformanceBasedRemuneration": 30_000_000,
        "RestrictedStockCompensation": 10_000_000,
    }
    assert categories[2]["number_of_officers"] is None
    assert categories[2]["total_amount"] == 5_000_000


def test_audit_fees_extracted_current_and_prior():
    p = "jpcrp_cor:"
    rows = [
        _row(f"{p}AuditFeesReportingCompany",
             "CurrentYearDuration", 30_000_000),
        _row(f"{p}AuditFeesReportingCompany",
             "Prior1YearDuration", 28_000_000),
        _row(f"{p}AuditFeesConsolidatedSubsidiaries",
             "CurrentYearDuration", 5_000_000),
        _row(f"{p}AuditFeesTotal", "CurrentYearDuration",
             35_000_000),
        _row(f"{p}NonAuditFeesReportingCompany",
             "CurrentYearDuration", "－"),
        _row(f"{p}NonAuditFeesTotal", "CurrentYearDuration",
             1_000_000),
        _row(f"{p}AuditFeesTotalNetworkFirms",
             "CurrentYearDuration", 2_000_000),
        _row(f"{p}NonAuditFeesReportingCompanyNetworkFirms",
             "CurrentYearDuration", 500_000),
    ]
    qualitative = _parse(_annual(rows))
    assert "audit_fees" not in qualitative["absent_items"]
    fees = qualitative["audit_fees"]
    assert fees["current"]["audit"] == {
        "reporting_company": 30_000_000,
        "consolidated_subsidiaries": 5_000_000,
        "total": 35_000_000,
    }
    assert fees["current"]["non_audit"]["reporting_company"] is None
    assert fees["current"]["non_audit"]["total"] == 1_000_000
    assert fees["current"]["network_firms"]["audit"]["total"] == \
        2_000_000
    assert fees["current"]["network_firms"]["non_audit"][
        "reporting_company"] == 500_000
    assert fees["prior"]["audit"]["reporting_company"] == 28_000_000
    assert fees["prior"]["audit"]["total"] is None


def test_text_block_detail_items_extracted():
    p = "jpcrp_cor:"
    rows = [
        _text(f"{p}OutsideDirectorsAndOutsideCorporateAuditors"
              "TextBlock", "<p>社外役員の状況です。</p>"),
        _text(f"{p}AnnexedConsolidatedDetailedScheduleOf"
              "BorrowingsTextBlock", "<p>連結の借入金明細です。</p>",
              context="CurrentYearDuration"),
        _text(f"{p}AnnexedDetailedScheduleOfBorrowingsFinancial"
              "StatementsTextBlock", "<p>単体の借入金明細です。</p>",
              context="CurrentYearDuration"),
        _text(f"{p}AnnexedConsolidatedDetailedScheduleOf"
              "CorporateBondsTextBlock",
              "<p>連結の社債明細です。</p>",
              context="CurrentYearDuration"),
        _text(f"{p}AnnexedDetailedScheduleOfCorporateBonds"
              "FinancialStatementsTextBlock",
              "<p>単体の社債明細です。</p>",
              context="CurrentYearDuration"),
    ]
    qualitative = _parse(_annual(rows))
    assert qualitative["outside_directors"] == "社外役員の状況です。"
    assert qualitative["borrowings_schedule"] == \
        "連結の借入金明細です。"
    assert qualitative["borrowings_schedule_nonconsolidated"] == \
        "単体の借入金明細です。"
    assert qualitative["corporate_bonds_schedule"] == \
        "連結の社債明細です。"
    assert qualitative[
        "corporate_bonds_schedule_nonconsolidated"] == \
        "単体の社債明細です。"
    for key in ("outside_directors", "borrowings_schedule",
                "borrowings_schedule_nonconsolidated",
                "corporate_bonds_schedule",
                "corporate_bonds_schedule_nonconsolidated"):
        assert key not in qualitative["absent_items"]


def test_major_customers_current_prior_and_nonconsolidated():
    p = "jpcrp_cor:InformationForEachOfMainCustomersTextBlock"
    rows = [
        _text(p, "<p>当期の主要顧客です。</p>",
              context="CurrentYearDuration"),
        _text(p, "<p>前期の主要顧客です。</p>",
              context="Prior1YearDuration"),
        _text(p, "<p>単体の主要顧客です。</p>",
              context="CurrentYearDuration_NonConsolidatedMember"),
    ]
    qualitative = _parse(_annual(rows))
    assert qualitative["major_customers"] == "当期の主要顧客です。"
    assert qualitative["major_customers_structured"] == {
        "prior_text": "前期の主要顧客です。"}
    assert "major_customers" not in qualitative["absent_items"]


def test_major_customers_nonconsolidated_only_and_ifrs_tag():
    p = "jpcrp_cor:InformationForEachOfMainCustomersTextBlock"
    qualitative = _parse(_annual([
        _text(p, "<p>単体の主要顧客です。</p>",
              context="CurrentYearDuration_NonConsolidatedMember"),
    ]))
    assert qualitative["major_customers"] == "単体の主要顧客です。"

    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES) + [
        _text("jpigp_cor:InformationAboutMajorCustomersIFRS"
              "TextBlock", "<p>IFRSの主要顧客です。</p>",
              context="CurrentYearDuration"),
    ]
    qualitative = parse_financial_csv(_csv_bytes(rows))["qualitative"]
    assert qualitative["major_customers"] == "IFRSの主要顧客です。"


def test_ghg_emissions_extracted_by_scope():
    p = "jpcrp_cor:"
    member = "_ConsolidatedAccountingGroupMember"
    rows = [
        _row(f"{p}GrossScope1GreenhouseGasEmissionsScope1And2"
             "GreenhouseGasEmissions",
             f"CurrentYearDuration{member}", "1200.5", unit="tCO2e"),
        _row(f"{p}GrossScope2GreenhouseGasEmissionsScope1And2"
             "GreenhouseGasEmissions",
             f"CurrentYearDuration{member}", 800, unit="tCO2e"),
        _row(f"{p}GrossScope1And2GreenhouseGasEmissionsScope1And2"
             "GreenhouseGasEmissions",
             f"CurrentYearDuration{member}", "2000.5", unit="tCO2e"),
        _row(f"{p}GrossScope1And2GreenhouseGasEmissionsScope1And2"
             "GreenhouseGasEmissions",
             f"Prior1YearDuration{member}", 2100, unit="tCO2e"),
        _row(f"{p}GrossScope3GreenhouseGasEmissions",
             "CurrentYearDuration", 5000, unit="tCO2e"),
        _row(f"{p}GrossScope12And3GreenhouseGasEmissions",
             "CurrentYearDuration", "7000.5", unit="tCO2e"),
        # 過去期の窓（前々期以前）は期間に紐づかないため拾わない。
        _row(f"{p}GrossScope3GreenhouseGasEmissions",
             "Prior2YearDuration", 9999, unit="tCO2e"),
    ]
    qualitative = _parse(_annual(rows))
    assert "ghg_emissions" not in qualitative["absent_items"]
    ghg = qualitative["ghg_emissions"]
    assert ghg["current"] == {
        "scope1": 1200.5,
        "scope2": 800,
        "scope1_and_2": 2000.5,
        "scope3": 5000,
        "scope1_2_and_3": 7000.5,
    }
    assert ghg["prior"]["scope1_and_2"] == 2100
    assert ghg["prior"]["scope3"] is None


def test_interim_has_no_detail_items():
    rows = _interim_rows(CURRENT_VALUES, PRIOR_VALUES) + \
        _policy_rows() + _remuneration_rows()
    qualitative = _parse(rows)
    for key in NEW_KEYS:
        assert key in qualitative["absent_items"]
    assert qualitative["policy_shareholdings"] is None


def test_snapshot_merges_detail_items_from_parent():
    doc = {
        "doc_id": "S100TEST",
        "doc_description": "有価証券報告書",
        "submit_datetime": datetime(2026, 6, 25),
        "period_start": date(2025, 4, 1),
        "period_end": date(2026, 3, 31),
    }
    parent = {**doc, "doc_id": "S100PARENT"}
    entry = {"document": doc, "fallback_documents": [parent]}
    empty = _parse(_annual())
    filled = _parse(_annual(_policy_rows()))
    parsed = {
        "S100TEST": {"qualitative": empty,
                     "period_start": date(2025, 4, 1),
                     "period_end": date(2026, 3, 31)},
        "S100PARENT": {"qualitative": filled,
                       "period_start": date(2025, 4, 1),
                       "period_end": date(2026, 3, 31)},
    }
    snapshots = build_qualitative_snapshots([entry], parsed)
    item = snapshots[0]["items"]["policy_shareholdings"]
    assert item["structured"]["reporting_company"]["summary"][
        "not_listed_issues"] == 3
    assert item["text"] is None
    # 親書類自身の分も履歴として残る。
    assert snapshots[1]["items"]["policy_shareholdings"][
        "structured"] is not None


def test_detail_rows_with_wrong_context_or_unit_ignored():
    p = "jpcrp_cor:"
    rows = [
        # 単位・コンテキストの合わない行は拾わない。
        _row(f"{p}AuditFeesTotal", "CurrentYearDuration", 100,
             unit="pure"),
        _row(f"{p}AuditFeesTotal", "FilingDateInstant", 100),
        _row(f"{p}GrossScope3GreenhouseGasEmissions",
             "CurrentYearDuration", 100, unit="JPY"),
        _row(f"{p}NumberOfIssuesSharesNotListedInvestment"
             "SharesHeldForPurposesOtherThanPureInvestment"
             "ReportingCompany", "CurrentYearInstant", 3,
             unit="JPY"),
        _row(f"{p}NumberOfIssuesSharesNotListedInvestment"
             "SharesHeldForPureInvestmentReportingCompany",
             "FilingDateInstant", 3, unit="pure"),
        _row(f"{p}NameOfSecuritiesDetailsOfSpecifiedInvestment"
             "EquitySecuritiesHeldForPurposesOtherThanPure"
             "InvestmentReportingCompany", "CurrentYearInstant",
             "架空商事株式会社", unit="-"),
        _row(f"{p}BookValueDetailsOfSpecifiedInvestmentEquity"
             "SecuritiesHeldForPurposesOtherThanPureInvestment"
             "ReportingCompany", "CurrentYearInstant_Row1Member",
             100, unit="pure"),
        # 前期行しか無い明細項目（名称）は拾わない。
        _row(f"{p}NameOfSecuritiesDetailsOfSpecifiedInvestment"
             "EquitySecuritiesHeldForPurposesOtherThanPure"
             "InvestmentReportingCompany",
             "Prior1YearInstant_Row1Member", "架空商事株式会社",
             unit="-"),
        # 役員報酬の対象外行（メンバーなし・単位違い・接尾辞なし）。
        _row(f"{p}TotalAmountOfRemunerationEtcRemunerationEtc"
             "ByCategoryOfDirectorsAndOtherOfficers",
             "CurrentYearDuration", 100),
        _row(f"{p}BaseRemunerationRemunerationEtcByCategoryOf"
             "DirectorsAndOtherOfficers",
             "CurrentYearDuration_DirectorsMember", 100,
             unit="pure"),
        _row(f"{p}RemunerationEtcByCategoryOfDirectorsAnd"
             "OtherOfficers",
             "CurrentYearDuration_DirectorsMember", 100),
    ]
    qualitative = _parse(_annual(rows))
    for key in ("policy_shareholdings", "directors_remuneration",
                "audit_fees", "ghg_emissions"):
        assert key in qualitative["absent_items"]


def test_detail_duplicate_same_value_deduped_conflict_fails():
    rows = _remuneration_rows()
    qualitative = _parse(_annual(rows + rows[:3]))
    assert qualitative["directors_remuneration"][
        "categories"][0]["total_amount"] == 100_000_000

    conflict = _row(
        "jpcrp_cor:BaseRemunerationRemunerationEtcByCategoryOf"
        "DirectorsAndOtherOfficers",
        "CurrentYearDuration_DirectorsExcludingOutside"
        "DirectorsMember", 1)
    with pytest.raises(ValueError):
        _parse(_annual(rows + [conflict]))

    audit = _row("jpcrp_cor:AuditFeesTotal",
                 "CurrentYearDuration", 100)
    assert _parse(_annual([audit, audit]))["audit_fees"][
        "current"]["audit"]["total"] == 100
    with pytest.raises(ValueError):
        _parse(_annual([audit, _row(
            "jpcrp_cor:AuditFeesTotal", "CurrentYearDuration",
            200)]))


def test_detail_non_numeric_value_fails():
    with pytest.raises(ValueError):
        _parse(_annual([_row(
            "jpcrp_cor:AuditFeesTotal", "CurrentYearDuration",
            "abc")]))
    with pytest.raises(ValueError):
        _parse(_annual([_row(
            "jpcrp_cor:GrossScope3GreenhouseGasEmissions",
            "CurrentYearDuration", "Infinity", unit="tCO2e")]))


def test_ghg_consolidated_member_preferred_over_plain():
    p = "jpcrp_cor:GrossScope1GreenhouseGasEmissionsScope1And2" \
        "GreenhouseGasEmissions"
    rows = [
        _row(p, "CurrentYearDuration", 999, unit="tCO2e"),
        _row(p, "CurrentYearDuration"
             "_ConsolidatedAccountingGroupMember", 100,
             unit="tCO2e"),
    ]
    ghg = _parse(_annual(rows))["ghg_emissions"]
    assert ghg["current"]["scope1"] == 100


def test_policy_second_largest_company_name_only():
    rows = [_row(
        "jpcrp_cor:NameOfGroupCompanyHoldingSecondLargest"
        "AmountOfInvestmentSharesInGroup", "CurrentYearInstant",
        "架空第二株式会社", unit="-")]
    policy = _parse(_annual(rows))["policy_shareholdings"]
    assert policy["reporting_company"] is None
    assert policy["largest_holding_company"] is None
    assert policy["second_largest_holding_company_name"] == \
        "架空第二株式会社"
