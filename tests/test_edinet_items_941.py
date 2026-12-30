"""Issue #941: EDINET財務系列へ損益・貸借・CFの内訳項目を蓄積する。

仕様の正は Issue #941 とそのコメント「着手時の確認と仕様の詳細
（2026-12-31）」。画面表示・AI文脈への供給は範囲外で、蓄積
（抽出項目の追加＋対応表の版上げ）までを固定する。

定義分けの要点:

- IFRSに経常利益は無く行なし。営業債権及びその他の債権・営業
  債務及びその他の債務は日本基準の売上債権・仕入債務と意味が
  違うため別項目キーで持つ。IFRSの投資有価証券は表示がほぼ
  無いため、その他の金融資産で補わず行なしにする。
- 日本基準の棚卸資産・売上債権・仕入債務は合計行があればそれを
  正とし、無ければ標準の内訳行を合算する（合計行と内訳行が
  併記される書類で二重計上しない）。
- 利息・配当の受取額（IFRSの分離表示）、株式発行収入（日本基準
  の通常発行＋新株予約権行使）、利息支払額（IFRSの営業・財務
  表示）、法人税支払額（支払行＋還付行）は合算して純額にする。
- 自己株式取得額・株式発行収入は初期値0で埋めない。行なしは
  absent_items に入り、財務CF合計行が取れている期間では
  「実施なし」、取れていない期間では欠損と解釈できる形を保つ。
- 銀行・保険など流動区分の無い様式でも抽出全体は失敗させず、
  該当項目だけ行なしにする。

実時刻・実ネットワークには依存しない。フィクスチャは実物の形
（タグ名・単位・コンテキスト）に沿って合成する。
"""
from app.edinet_financial_csv import parse_financial_csv
from app.edinet_financial_items import (
    EXTRACTION_MAPPING_VERSION,
    ITEM_KEYS,
)
from test_edinet_financials_432 import (
    _csv_row,
    _financial_csv_bytes,
)
from test_edinet_financials_ifrs_437 import _dei_rows

NEW_KEYS = [
    "gross_profit", "selling_general_administrative_expenses",
    "ordinary_income", "profit_before_tax", "income_taxes",
    "profit_attributable_to_noncontrolling_interests",
    "comprehensive_income", "current_assets", "current_liabilities",
    "inventories", "trade_receivables", "trade_payables",
    "trade_and_other_receivables", "trade_and_other_payables",
    "property_plant_and_equipment", "investment_securities",
    "noncontrolling_interests", "retained_earnings",
    "retirement_benefit_liability",
    "interest_and_dividends_received", "interest_paid",
    "income_taxes_paid", "treasury_stock_purchase",
    "proceeds_from_share_issuance",
]

# 日本基準の単一行項目（要素ID→期待値）。期間項目と時点項目を混ぜる。
JAPANESE_SINGLE = {
    "jppfs_cor:GrossProfit": ("gross_profit", 30_000_000_000, "Duration"),
    "jppfs_cor:SellingGeneralAndAdministrativeExpenses": (
        "selling_general_administrative_expenses", 22_000_000_000,
        "Duration"),
    "jppfs_cor:OrdinaryIncome": (
        "ordinary_income", 8_000_000_000, "Duration"),
    "jppfs_cor:IncomeBeforeIncomeTaxes": (
        "profit_before_tax", 7_900_000_000, "Duration"),
    "jppfs_cor:IncomeTaxes": ("income_taxes", 2_400_000_000, "Duration"),
    "jppfs_cor:ProfitLossAttributableToNonControllingInterests": (
        "profit_attributable_to_noncontrolling_interests",
        100_000_000, "Duration"),
    "jppfs_cor:ComprehensiveIncome": (
        "comprehensive_income", 6_000_000_000, "Duration"),
    "jppfs_cor:CurrentAssets": (
        "current_assets", 80_000_000_000, "Instant"),
    "jppfs_cor:CurrentLiabilities": (
        "current_liabilities", 40_000_000_000, "Instant"),
    "jppfs_cor:PropertyPlantAndEquipment": (
        "property_plant_and_equipment", 50_000_000_000, "Instant"),
    "jppfs_cor:InvestmentSecurities": (
        "investment_securities", 10_000_000_000, "Instant"),
    "jppfs_cor:NonControllingInterests": (
        "noncontrolling_interests", 5_000_000_000, "Instant"),
    "jppfs_cor:RetainedEarnings": (
        "retained_earnings", 45_000_000_000, "Instant"),
    "jppfs_cor:NetDefinedBenefitLiability": (
        "retirement_benefit_liability", 3_000_000_000, "Instant"),
    "jppfs_cor:InterestAndDividendsIncomeReceivedOpeCFInvCF": (
        "interest_and_dividends_received", 900_000_000, "Duration"),
    "jppfs_cor:InterestExpensesPaidOpeCFFinCF": (
        "interest_paid", -400_000_000, "Duration"),
    "jppfs_cor:PurchaseOfTreasuryStockFinCF": (
        "treasury_stock_purchase", -1_500_000_000, "Duration"),
}


def _rows(elements, *, prior=False, suffix=""):
    """要素ID→値のdictを当期（または前期）のCSV行にする。"""
    dur = "Prior1YearDuration" if prior else "CurrentYearDuration"
    inst = "Prior1YearInstant" if prior else "CurrentYearInstant"
    rows = []
    for element, (value, kind) in elements.items():
        context = (dur if kind == "Duration" else inst) + suffix
        rows.append(_csv_row(
            element, context, "－" if value is None else value,
            basis="連結" if not suffix else "個別",
            relative="前期" if prior else "当期",
            kind="期間" if kind == "Duration" else "時点"))
    return rows


def _parse(rows):
    return parse_financial_csv(_financial_csv_bytes(rows))


def _base_japanese_rows():
    # 連結・単体の判定と財務CF合計行の有無の材料になる既存項目。
    return _rows({
        "jppfs_cor:NetSales": (98_000_000_000, "Duration"),
        "jppfs_cor:NetCashProvidedByUsedInFinancingActivities": (
            -1_000_000_000, "Duration"),
    })


def test_new_item_keys_registered_and_version_bumped():
    for key in NEW_KEYS:
        assert key in ITEM_KEYS, key
    assert len(ITEM_KEYS) == 58  # #943で特別損益2項目を追加
    assert EXTRACTION_MAPPING_VERSION == 10  # #943で版10へ


def test_japanese_single_line_items_current_and_prior():
    current = {element: (value, kind) for element, (_, value, kind)
               in JAPANESE_SINGLE.items()}
    prior = {element: (value - 100_000_000, kind)
             for element, (_, value, kind) in JAPANESE_SINGLE.items()}
    result = _parse(_base_japanese_rows() + _rows(current)
                    + _rows(prior, prior=True))
    assert result["accounting_standard"] == "japanese"
    for _, (key, value, _) in JAPANESE_SINGLE.items():
        assert result["current"][key] == value, key
        assert result["prior"][key] == value - 100_000_000, key
        assert key not in result["absent_items"], key
    # IFRS専用の営業債権及びその他の債権等は日本基準では行なし。
    for key in ("trade_and_other_receivables",
                "trade_and_other_payables"):
        assert result["current"][key] is None
        assert key in result["absent_items"]


def test_japanese_inventories_sum_of_components():
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:MerchandiseAndFinishedGoods": (5_000_000_000, "Instant"),
        "jppfs_cor:WorkInProcess": (2_000_000_000, "Instant"),
        "jppfs_cor:RawMaterialsAndSupplies": (1_000_000_000, "Instant"),
        "jppfs_cor:RealEstateForSale": (500_000_000, "Instant"),
    }))
    assert result["current"]["inventories"] == 8_500_000_000
    assert "inventories" not in result["absent_items"]


def test_japanese_inventories_total_wins_over_components():
    """合計行と内訳行が併記されても二重計上しない。"""
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:Inventories": (8_000_000_000, "Instant"),
        "jppfs_cor:Merchandise": (5_000_000_000, "Instant"),
        "jppfs_cor:Supplies": (1_000_000_000, "Instant"),
    }))
    assert result["current"]["inventories"] == 8_000_000_000


def test_japanese_trade_receivables_and_payables_sum():
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:NotesReceivableTrade": (1_000_000_000, "Instant"),
        "jppfs_cor:AccountsReceivableTrade": (9_000_000_000, "Instant"),
        "jppfs_cor:ElectronicallyRecordedMonetaryClaimsOperatingCA": (
            2_000_000_000, "Instant"),
        # 契約資産は売上債権に含めない。
        "jppfs_cor:ContractAssets": (3_000_000_000, "Instant"),
        "jppfs_cor:AccountsPayableTrade": (7_000_000_000, "Instant"),
        "jppfs_cor:ElectronicallyRecordedObligationsOperatingCL": (
            1_500_000_000, "Instant"),
    }))
    assert result["current"]["trade_receivables"] == 12_000_000_000
    assert result["current"]["trade_payables"] == 8_500_000_000


def test_japanese_trade_combined_total_rows():
    """内訳が無く合計行だけの書類は合計行＋電子記録債権・債務。"""
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:NotesAndAccountsReceivableTrade": (
            10_000_000_000, "Instant"),
        "jppfs_cor:ElectronicallyRecordedMonetaryClaimsOperatingCA": (
            2_000_000_000, "Instant"),
        "jppfs_cor:NotesAndAccountsPayableTrade": (
            8_000_000_000, "Instant"),
    }))
    assert result["current"]["trade_receivables"] == 12_000_000_000
    assert result["current"]["trade_payables"] == 8_000_000_000


def test_japanese_income_taxes_paid_variants_and_refund():
    # 「支払額又は還付額（△は支払）」の行だけの書類。
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:IncomeTaxesPaidRefundOpeCF": (
            -2_000_000_000, "Duration"),
    }))
    assert result["current"]["income_taxes_paid"] == -2_000_000_000
    # 支払行と還付行が別にある書類は純額にする。
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:IncomeTaxesPaidOpeCF": (-2_300_000_000, "Duration"),
        "jppfs_cor:IncomeTaxesRefundOpeCF": (300_000_000, "Duration"),
    }))
    assert result["current"]["income_taxes_paid"] == -2_000_000_000


def test_japanese_share_issuance_sum():
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:ProceedsFromIssuanceOfCommonStockFinCF": (
            5_000_000_000, "Duration"),
        "jppfs_cor:ProceedsFromIssuanceOfStockResultingFrom"
        "ExerciseOfSubscriptionRightsToSharesFinCF": (
            200_000_000, "Duration"),
    }))
    assert result["current"]["proceeds_from_share_issuance"] == \
        5_200_000_000


def test_treasury_purchase_absent_is_not_zero():
    """行なしは0で埋めず absent_items に入れる（実施なしと欠損の区別）。"""
    result = _parse(_base_japanese_rows())
    for key in ("treasury_stock_purchase",
                "proceeds_from_share_issuance"):
        assert result["current"][key] is None
        assert key in result["absent_items"]
    # 財務CF合計行は取れているため「実施なし」と解釈できる材料が残る。
    assert "financing_cash_flow" not in result["absent_items"]
    # 行があって「－」なら行ありの値なしとして確定する。
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:PurchaseOfTreasuryStockFinCF": (None, "Duration"),
    }))
    assert result["current"]["treasury_stock_purchase"] is None
    assert "treasury_stock_purchase" not in result["absent_items"]


def test_aggregate_all_dash_is_present_none():
    result = _parse(_base_japanese_rows() + _rows({
        "jppfs_cor:MerchandiseAndFinishedGoods": (None, "Instant"),
        "jppfs_cor:WorkInProcess": (None, "Instant"),
    }))
    assert result["current"]["inventories"] is None
    assert "inventories" not in result["absent_items"]


def test_bank_like_format_does_not_fail_extraction():
    """流動区分の無い様式でも抽出全体は失敗せず行なしになる。"""
    result = _parse(_rows({
        "jppfs_cor:OrdinaryIncome": (100_000_000_000, "Duration"),
        "jppfs_cor:Assets": (1_000_000_000_000, "Instant"),
        "jppfs_cor:NetAssets": (50_000_000_000, "Instant"),
    }))
    assert result["current"]["ordinary_income"] == 100_000_000_000
    for key in ("current_assets", "current_liabilities",
                "inventories", "trade_receivables"):
        assert result["current"][key] is None
        assert key in result["absent_items"]


def _ifrs_rows(elements):
    return _dei_rows("IFRS") + _rows({
        "jpigp_cor:RevenueIFRS": (98_000_000_000, "Duration"),
        "jpigp_cor:NetCashProvidedByUsedInFinancingActivitiesIFRS": (
            -1_000_000_000, "Duration"),
        **elements,
    })


def test_ifrs_items_and_definition_splits():
    result = _parse(_ifrs_rows({
        "jpigp_cor:GrossProfitIFRS": (30_000_000_000, "Duration"),
        "jpigp_cor:SellingGeneralAndAdministrativeExpensesIFRS": (
            22_000_000_000, "Duration"),
        "jpigp_cor:ProfitLossBeforeTaxIFRS": (
            7_900_000_000, "Duration"),
        "jpigp_cor:IncomeTaxExpenseIFRS": (2_400_000_000, "Duration"),
        "jpigp_cor:ProfitLossAttributableToNonControllingInterestsIFRS": (
            100_000_000, "Duration"),
        "jpigp_cor:ComprehensiveIncomeIFRS": (6_000_000_000, "Duration"),
        "jpigp_cor:CurrentAssetsIFRS": (80_000_000_000, "Instant"),
        "jpigp_cor:TotalCurrentLiabilitiesIFRS": (
            40_000_000_000, "Instant"),
        "jpigp_cor:InventoriesCAIFRS": (8_000_000_000, "Instant"),
        "jpigp_cor:TradeAndOtherReceivablesCAIFRS": (
            13_000_000_000, "Instant"),
        "jpigp_cor:TradeAndOtherPayablesCLIFRS": (
            9_000_000_000, "Instant"),
        "jpigp_cor:PropertyPlantAndEquipmentIFRS": (
            50_000_000_000, "Instant"),
        "jpigp_cor:NonControllingInterestsIFRS": (
            5_000_000_000, "Instant"),
        "jpigp_cor:RetainedEarningsIFRS": (45_000_000_000, "Instant"),
        "jpigp_cor:RetirementBenefitLiabilityNCLIFRS": (
            3_000_000_000, "Instant"),
        "jpigp_cor:PaymentsForPurchaseOfTreasurySharesFinCFIFRS": (
            -1_500_000_000, "Duration"),
        "jpigp_cor:ProceedsFromIssuanceOfSharesFinCFIFRS": (
            5_000_000_000, "Duration"),
        # その他の金融資産で投資有価証券を補わない。
        "jpigp_cor:OtherFinancialAssetsNCAIFRS": (
            12_000_000_000, "Instant"),
    }))
    assert result["accounting_standard"] == "ifrs"
    expected = {
        "gross_profit": 30_000_000_000,
        "selling_general_administrative_expenses": 22_000_000_000,
        "profit_before_tax": 7_900_000_000,
        "income_taxes": 2_400_000_000,
        "profit_attributable_to_noncontrolling_interests": 100_000_000,
        "comprehensive_income": 6_000_000_000,
        "current_assets": 80_000_000_000,
        "current_liabilities": 40_000_000_000,
        "inventories": 8_000_000_000,
        "trade_and_other_receivables": 13_000_000_000,
        "trade_and_other_payables": 9_000_000_000,
        "property_plant_and_equipment": 50_000_000_000,
        "noncontrolling_interests": 5_000_000_000,
        "retained_earnings": 45_000_000_000,
        "retirement_benefit_liability": 3_000_000_000,
        "treasury_stock_purchase": -1_500_000_000,
        "proceeds_from_share_issuance": 5_000_000_000,
    }
    for key, value in expected.items():
        assert result["current"][key] == value, key
        assert key not in result["absent_items"], key
    # 経常利益はIFRSに無く、売上債権・仕入債務へ営業債権及び
    # その他の債権等を混ぜない。投資有価証券も補わない。
    for key in ("ordinary_income", "trade_receivables",
                "trade_payables", "investment_securities"):
        assert result["current"][key] is None, key
        assert key in result["absent_items"], key


def test_ifrs_cash_flow_split_lines_are_summed():
    result = _parse(_ifrs_rows({
        "jpigp_cor:InterestReceivedOpeCFIFRS": (400_000_000, "Duration"),
        "jpigp_cor:DividendsReceivedOpeCFIFRS": (500_000_000, "Duration"),
        "jpigp_cor:InterestPaidFinCFIFRS": (-400_000_000, "Duration"),
        "jpigp_cor:IncomeTaxesRefundPaidOpeCFIFRS": (
            -2_000_000_000, "Duration"),
        "jpigp_cor:IncomeTaxesRefundOpeCFIFRS": (300_000_000, "Duration"),
    }))
    assert result["current"]["interest_and_dividends_received"] == \
        900_000_000
    assert result["current"]["interest_paid"] == -400_000_000
    assert result["current"]["income_taxes_paid"] == -1_700_000_000


def test_ifrs_combined_interest_dividends_wins():
    result = _parse(_ifrs_rows({
        "jpigp_cor:InterestAndDividendsReceivedOpeCFIFRS": (
            900_000_000, "Duration"),
    }))
    assert result["current"]["interest_and_dividends_received"] == \
        900_000_000


def test_aggregate_only_document_still_resolves_basis():
    """合算の内訳行だけの書類でも連結判定と抽出ができる。"""
    result = _parse(_rows({
        "jppfs_cor:MerchandiseAndFinishedGoods": (5_000_000_000, "Instant"),
        "jppfs_cor:WorkInProcess": (2_000_000_000, "Instant"),
    }))
    assert result["basis"] == "consolidated"
    assert result["current"]["inventories"] == 7_000_000_000


def test_interim_aggregate_items():
    """半期報告書の中間期コンテキストでも合算項目を抽出する。"""
    rows = [
        _csv_row("jppfs_cor:NetSales", "InterimDuration", 50_000_000_000),
        _csv_row("jppfs_cor:MerchandiseAndFinishedGoods",
                 "InterimInstant", 5_000_000_000, kind="時点"),
        _csv_row("jppfs_cor:WorkInProcess", "InterimInstant",
                 2_000_000_000, kind="時点"),
        _csv_row("jppfs_cor:PurchaseOfTreasuryStockFinCF",
                 "InterimDuration", -300_000_000),
    ]
    result = _parse(rows)
    assert result["current"]["inventories"] == 7_000_000_000
    assert result["current"]["treasury_stock_purchase"] == -300_000_000
