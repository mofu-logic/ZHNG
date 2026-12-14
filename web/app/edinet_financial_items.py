"""EDINET財務項目の項目キーと会計基準ごとの候補要素ID（#432、#437）。

対応表の正はここ1か所。抽出（edinet_financial_csv）、期間の
組み立て（edinet_financial_periods）、表示
（core/ai_edinet_financials）が項目キーを共有する。
"""

# 全項目キー（日本基準19項目＋IFRS向け新設5項目、Issue #437）。
# values / absent_items は会計基準によらず常に全キーを対象にする。
ITEM_KEYS = (
    "operating_cash_flow",
    "investing_cash_flow",
    "financing_cash_flow",
    "capex_tangible",
    "capex_intangible",
    "depreciation_amortization",
    "net_sales",
    "operating_income",
    "profit_attributable_to_owners",
    "cash_and_cash_equivalents",
    "cash_and_deposits",
    "net_assets",
    "shareholders_equity",
    "dividends_paid",
    "short_term_loans",
    "current_portion_of_long_term_loans",
    "long_term_loans",
    "current_portion_of_bonds",
    "bonds_payable",
    "capex_combined",
    "interest_bearing_liabilities_current",
    "interest_bearing_liabilities_noncurrent",
    "lease_liabilities_current",
    "lease_liabilities_noncurrent",
)

# 日本基準の項目キー→要素ID。1年内償還予定社債は実物CSVで
# CurrentPortionOfBonds であることを確認済み（2026-12-11）。
ITEM_ELEMENTS = {
    "operating_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInOperatingActivities",
    "investing_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInInvestmentActivities",
    "financing_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInFinancingActivities",
    "capex_tangible":
        "jppfs_cor:PurchaseOfPropertyPlantAndEquipmentInvCF",
    "capex_intangible":
        "jppfs_cor:PurchaseOfIntangibleAssetsInvCF",
    "depreciation_amortization":
        "jppfs_cor:DepreciationAndAmortizationOpeCF",
    "net_sales": "jppfs_cor:NetSales",
    "operating_income": "jppfs_cor:OperatingIncome",
    "profit_attributable_to_owners":
        "jppfs_cor:ProfitLossAttributableToOwnersOfParent",
    "cash_and_cash_equivalents": "jppfs_cor:CashAndCashEquivalents",
    "cash_and_deposits": "jppfs_cor:CashAndDeposits",
    "net_assets": "jppfs_cor:NetAssets",
    "shareholders_equity": "jppfs_cor:ShareholdersEquity",
    "dividends_paid": "jppfs_cor:CashDividendsPaidFinCF",
    "short_term_loans": "jppfs_cor:ShortTermLoansPayable",
    "current_portion_of_long_term_loans":
        "jppfs_cor:CurrentPortionOfLongTermLoansPayable",
    "long_term_loans": "jppfs_cor:LongTermLoansPayable",
    "current_portion_of_bonds": "jppfs_cor:CurrentPortionOfBonds",
    "bonds_payable": "jppfs_cor:BondsPayable",
}

# IFRSの項目キー→候補要素ID（優先順、Issue #437着手前検証）。
# 候補同士の値の食い違いはエラーにせず優先順で選ぶ。現金及び
# 預金と日本基準の有利子負債5区分はIFRSに対応タグが無く行なし。
# 設備投資の合算表示・有利子負債の流動／非流動集約・リース負債は
# 専用項目キーで受ける（リース負債は集約行へ足し込まない）。
IFRS_ELEMENTS = {
    "operating_cash_flow": (
        "jpigp_cor:NetCashProvidedByUsedInOperatingActivitiesIFRS",),
    "investing_cash_flow": (
        "jpigp_cor:NetCashProvidedByUsedInInvestingActivitiesIFRS",),
    "financing_cash_flow": (
        "jpigp_cor:NetCashProvidedByUsedInFinancingActivitiesIFRS",),
    "capex_tangible": (
        "jpigp_cor:PurchaseOfPropertyPlantAndEquipmentInvCFIFRS",),
    "capex_intangible": (
        "jpigp_cor:PurchaseOfIntangibleAssetsInvCFIFRS",),
    "capex_combined": (
        "jpigp_cor:PurchaseOfPropertyPlantAndEquipment"
        "AndIntangibleAssetsInvCFIFRS",),
    "depreciation_amortization": (
        "jpigp_cor:DepreciationAndAmortizationOpeCFIFRS",
        "jpigp_cor:DepreciationAndAmortizationOfIntangibleAssets"
        "OpeCFIFRS",
        "jpigp_cor:DepreciationExpenseOpeCFIFRS",
    ),
    "net_sales": (
        "jpigp_cor:RevenueIFRS",
        "jpigp_cor:NetSalesIFRS",
        "jpigp_cor:Revenue2IFRS",
    ),
    "operating_income": ("jpigp_cor:OperatingProfitLossIFRS",),
    "profit_attributable_to_owners": (
        "jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS",),
    "cash_and_cash_equivalents": (
        "jpigp_cor:CashAndCashEquivalentsIFRS",),
    "net_assets": ("jpigp_cor:EquityIFRS",),
    "shareholders_equity": (
        "jpigp_cor:EquityAttributableToOwnersOfParentIFRS",),
    "dividends_paid": (
        "jpigp_cor:DividendsPaidFinCFIFRS",
        "jpigp_cor:DividendsPaidToOwnersOfParentFinCFIFRS",
    ),
    "interest_bearing_liabilities_current": (
        "jpigp_cor:InterestBearingLiabilitiesCLIFRS",
        "jpigp_cor:BondsAndBorrowingsCLIFRS",
        "jpigp_cor:BorrowingsCLIFRS",
    ),
    "interest_bearing_liabilities_noncurrent": (
        "jpigp_cor:InterestBearingLiabilitiesNCLIFRS",
        "jpigp_cor:BondsAndBorrowingsNCLIFRS",
        "jpigp_cor:BorrowingsNCLIFRS",
        "jpigp_cor:LongTermDebtNCLIFRS",
    ),
    "lease_liabilities_current": (
        "jpigp_cor:LeaseLiabilitiesCLIFRS",),
    "lease_liabilities_noncurrent": (
        "jpigp_cor:LeaseLiabilitiesNCLIFRS",),
}

# 会社拡張タグのみで表示する企業向け。接頭辞は書類ごとに変わる
# ためローカル名（接頭辞を除いた部分）の完全一致で照合し、標準
# タグが無い場合の最終候補に限る（部分一致はしない）。実物確認
# できた名前だけを置く（#437、2026-12-14のサンプリング決定）。
# リース込み集約行（BondsBorrowingsAndLeaseObligationsCLIFRS／
# NCLIFRS）と、範囲が未確認・範囲の違うタグ
# （FinancingLiabilitiesCLIFRS／NCLIFRS、
# FinancialLiabilitiesNCLIFRS、InsuranceRevenueIFRS等）は入れず、
# 該当する企業では欠損として明示する。設備投資合算の拡張タグは
# 投資不動産の取得を含むため、表示側でその旨を注記する。
IFRS_EXTENSION_LOCAL_NAMES = {
    "net_sales": (
        "TotalNetRevenuesIFRS",
        "OperatingRevenuesIFRS",
    ),
    "interest_bearing_liabilities_current": (
        "ShortTermDebtCLIFRS",
    ),
    "interest_bearing_liabilities_noncurrent": (
        "LongTermDebtIFRSNCLIFRS",
    ),
    "capex_combined": (
        "PurchaseOfPropertyPlantAndEquipmentIntangibleAssets"
        "AndInvestmentPropertyInvCFIFRS",
    ),
}

# 対応表の版。候補の追加・変更で既存キャッシュの再抽出が要る
# ときに上げる。版を持たない旧キャッシュ（NULL）は版1として扱い、
# IFRS期間を含むものだけ stale にする（日本基準のみの系列は
# IFRS対応表の変更で無効化しない）。
EXTRACTION_MAPPING_VERSION = 2
