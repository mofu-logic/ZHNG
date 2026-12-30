"""EDINET財務項目の項目キーと会計基準ごとの候補要素ID（#432、#437）。

対応表の正はここ1か所。抽出（edinet_financial_csv）、期間の
組み立て（edinet_financial_periods）、表示
（core/ai_edinet_financials）が項目キーを共有する。
"""

# 全項目キー（日本基準19項目＋IFRS向け新設5項目（#437）＋
# 総資産・EPS・発行済株式総数の4項目（#472）＋1株配当2項目
# （#523）＋評価・換算差額等・自己株式数の2項目（#585））。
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
    "total_assets",
    "basic_eps",
    "diluted_eps",
    "issued_shares",
    "dividend_per_share",
    "interim_dividend_per_share",
    "valuation_and_translation_adjustments",
    "treasury_shares",
)

# 1株配当の項目キー（#523）。有報の経営指標等の表に当期＋過去
# 4期の5年窓があり、窓の抽出と系列化で共有する。
DIVIDEND_ITEM_KEYS = ("dividend_per_share",
                      "interim_dividend_per_share")

# 項目キー→期待するユニットID。円の項目以外（EPS・配当は円／株、
# 発行済株式総数は株）は単位の合わない行を拾わない（#472）。
ITEM_UNITS = {
    "basic_eps": "JPYPerShares",
    "diluted_eps": "JPYPerShares",
    "issued_shares": "shares",
    "treasury_shares": "shares",
    "dividend_per_share": "JPYPerShares",
    "interim_dividend_per_share": "JPYPerShares",
}
DEFAULT_ITEM_UNIT = "JPY"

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
    "total_assets": "jppfs_cor:Assets",
    # 経営指標等（#472）。EPSは連結行（接尾辞なし）を優先し、
    # 単体しか無い会社では単体行を使う。発行済株式総数は提出会社
    # （単体）の表にだけあり、自己株式を含む総数。
    "basic_eps":
        "jpcrp_cor:BasicEarningsLossPerShareSummaryOfBusinessResults",
    "diluted_eps":
        "jpcrp_cor:DilutedEarningsPerShareSummaryOfBusinessResults",
    "issued_shares":
        "jpcrp_cor:TotalNumberOfIssuedSharesSummaryOfBusinessResults",
    # 1株配当（#523）。提出会社（単体）の経営指標等の表の標準
    # タグで、年間配当は特別配当込み。発行済株式総数と同じ例外で
    # 単体行を正とし、単体行が無い期間だけ接尾辞なしの行で補う
    # （2026-12-18、7595有報で実物確認。連結行は無い）。
    "dividend_per_share":
        "jpcrp_cor:DividendPaidPerShareSummaryOfBusinessResults",
    "interim_dividend_per_share":
        "jpcrp_cor:InterimDividendPaidPerShare"
        "SummaryOfBusinessResults",
    # 自己資本の構成（#585）。日本基準の自己資本は株主資本＋
    # 評価・換算差額等。自己株式数は所有者別状況のメンバーなし
    # 合計行だけが正で、所有者別行（メンバー付き）は拾わない。
    "valuation_and_translation_adjustments":
        "jppfs_cor:ValuationAndTranslationAdjustments",
    "treasury_shares":
        "jpcrp_cor:TotalNumberOfSharesHeldTreasurySharesEtc",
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
    "total_assets": ("jpigp_cor:AssetsIFRS",),
    # IFRSの経営指標等（#472）。単体（日本基準）のEPS行では
    # 補わない。発行済株式総数は日本基準と同じ提出会社（単体）の
    # 表の行が正（連結・単体の区別がないため）。
    "basic_eps": (
        "jpcrp_cor:BasicEarningsLossPerShareIFRS"
        "SummaryOfBusinessResults",),
    "diluted_eps": (
        "jpcrp_cor:DilutedEarningsLossPerShareIFRS"
        "SummaryOfBusinessResults",),
    "issued_shares": (
        "jpcrp_cor:TotalNumberOfIssuedSharesSummaryOfBusinessResults",),
    # 1株配当はIFRSでも日本基準と同じ標準タグ（#523）。配当は
    # 提出会社（単体）の表にだけあるため、EPSと違い単体行を正と
    # し、単体行が無い期間だけ接尾辞なしの行で補う。
    "dividend_per_share": (
        "jpcrp_cor:DividendPaidPerShareSummaryOfBusinessResults",),
    "interim_dividend_per_share": (
        "jpcrp_cor:InterimDividendPaidPerShare"
        "SummaryOfBusinessResults",),
    # 自己株式数はIFRSでも同じ標準タグ（#585）。評価・換算
    # 差額等は抽出しない。IFRSの親会社帰属持分にはその他の
    # 資本の構成要素が既に含まれるため、足すと二重計上になる。
    "treasury_shares": (
        "jpcrp_cor:TotalNumberOfSharesHeldTreasurySharesEtc",),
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

# 定性情報4件の項目キー（#541）。大株主は文面と構造化行を
# 1項目として数えるため、項目は5つになる。
QUALITATIVE_ITEM_KEYS = (
    "dividend_policy",
    "business_description",
    "major_shareholders",
    "shareholding_by_category",
    "business_policy",
)

# 定性情報の項目キー→テキストブロックの要素ID（jpcrp_cor 標準
# タグ。会社拡張タグには依存しない）。2026-12-19に7595・9432・
# 8306・7203の最新有報CSVで実物確認済み（コンテキストは
# FilingDateInstant）。
QUALITATIVE_TEXT_ELEMENTS = {
    "dividend_policy": "jpcrp_cor:DividendPolicyTextBlock",
    "business_description":
        "jpcrp_cor:DescriptionOfBusinessTextBlock",
    "major_shareholders": "jpcrp_cor:MajorShareholdersTextBlock",
    "shareholding_by_category":
        "jpcrp_cor:ShareholdingByShareholderCategoryTextBlock",
    "business_policy": (
        "jpcrp_cor:BusinessPolicyBusinessEnvironmentIssues"
        "ToAddressEtcTextBlock"),
}

# セグメント別外部顧客向け売上高の要素ID（#942）。会計基準
# ごとに候補を優先順で持つ。IFRSは売上収益表示と売上高表示で
# 要素が分かれる。抽出は edinet_segment_csv が担う。
SEGMENT_EXTERNAL_SALES_ELEMENTS = {
    "japanese": ("jpcrp_cor:RevenuesFromExternalCustomers",),
    "ifrs": (
        "jpigp_cor:RevenueFromExternalCustomersIFRS",
        "jpigp_cor:SalesToExternalCustomersIFRS",
    ),
}

# 大株主の構造化行の列→要素ID（#541、実物確認済み）。
# コンテキストは CurrentYearInstant_No{順位}MajorShareholdersMember。
# 株式数（単位 shares）と割合（単位 pure の小数。0.1234 =
# 12.34%）は接尾辞なし行が自己株式の行になるため、メンバー
# 接尾辞の行だけを拾う。住所（AddressMajorShareholders）は
# 文脈に不要なため抽出しない。
MAJOR_SHAREHOLDER_ELEMENTS = {
    "name": "jpcrp_cor:NameMajorShareholders",
    "shares": "jpcrp_cor:NumberOfSharesHeld",
    "shareholding_ratio": "jpcrp_cor:ShareholdingRatio",
}

# 対応表の版。候補の追加・変更で既存キャッシュの再抽出が要る
# ときに上げる。版を持たない旧キャッシュ（NULL）は版1として扱う。
# 版3（#472）・版4（#523）の新項目、版5（#523修正）の配当の
# 単体行抽出・発行済株式総数の小数表記対応、版6（#541）の
# 定性情報4件の抽出は日本基準・IFRSの両方に及ぶため、版が
# 古いキャッシュは基準によらず stale にして再抽出する。
# 版7（#585）の評価・換算差額等・自己株式数も両基準に及ぶ
# （IFRSは自己株式数のみ）ため、同じく基準によらず stale。
# 版8（#942）のセグメント別外部顧客向け売上高も両基準に及ぶ
# ため、同じく基準によらず stale にして過去分を再抽出する。
EXTRACTION_MAPPING_VERSION = 8
