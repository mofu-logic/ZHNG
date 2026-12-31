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
    # 損益・貸借・キャッシュフローの内訳（#941）。営業債権及び
    # その他の債権・営業債務及びその他の債務はIFRSの表示で、
    # 日本基準の売上債権・仕入債務と意味が違うため別キー。
    "gross_profit",
    "selling_general_administrative_expenses",
    "ordinary_income",
    "profit_before_tax",
    "income_taxes",
    "profit_attributable_to_noncontrolling_interests",
    "comprehensive_income",
    "current_assets",
    "current_liabilities",
    "inventories",
    "trade_receivables",
    "trade_payables",
    "trade_and_other_receivables",
    "trade_and_other_payables",
    "property_plant_and_equipment",
    "investment_securities",
    "noncontrolling_interests",
    "retained_earnings",
    "retirement_benefit_liability",
    "interest_and_dividends_received",
    "interest_paid",
    "income_taxes_paid",
    "treasury_stock_purchase",
    "proceeds_from_share_issuance",
    "extraordinary_income",
    "extraordinary_loss",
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
    # 損益・貸借・キャッシュフローの内訳（#941、2026-12-31に
    # 最新有報の標本で実物確認）。合算で組み立てる項目
    # （棚卸資産・売上債権・仕入債務・法人税支払額・株式発行
    # 収入）は AGGREGATE_ELEMENTS 側に置く。自己株式取得額は
    # 財務CFの行が正で、行なしは初期値0で埋めず absent_items
    # に入れる（財務CF合計行が取れている期間では実施なし、
    # 取れていない期間では欠損と解釈できる）。
    "gross_profit": "jppfs_cor:GrossProfit",
    "selling_general_administrative_expenses":
        "jppfs_cor:SellingGeneralAndAdministrativeExpenses",
    "ordinary_income": "jppfs_cor:OrdinaryIncome",
    "profit_before_tax": "jppfs_cor:IncomeBeforeIncomeTaxes",
    "income_taxes": "jppfs_cor:IncomeTaxes",
    "profit_attributable_to_noncontrolling_interests":
        "jppfs_cor:ProfitLossAttributableToNonControllingInterests",
    "comprehensive_income": "jppfs_cor:ComprehensiveIncome",
    "current_assets": "jppfs_cor:CurrentAssets",
    "current_liabilities": "jppfs_cor:CurrentLiabilities",
    "property_plant_and_equipment":
        "jppfs_cor:PropertyPlantAndEquipment",
    "investment_securities": "jppfs_cor:InvestmentSecurities",
    "noncontrolling_interests": "jppfs_cor:NonControllingInterests",
    "retained_earnings": "jppfs_cor:RetainedEarnings",
    "retirement_benefit_liability":
        "jppfs_cor:NetDefinedBenefitLiability",
    "interest_and_dividends_received":
        "jppfs_cor:InterestAndDividendsIncomeReceivedOpeCFInvCF",
    "interest_paid": "jppfs_cor:InterestExpensesPaidOpeCFFinCF",
    "treasury_stock_purchase":
        "jppfs_cor:PurchaseOfTreasuryStockFinCF",
    # 特別損益（#943）。日本基準の損益計算書の区分で、IFRSに
    # 対応する区分は無いためIFRSでは行なしにする。
    "extraordinary_income": "jppfs_cor:ExtraordinaryIncome",
    "extraordinary_loss": "jppfs_cor:ExtraordinaryLoss",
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
    # 損益・貸借・キャッシュフローの内訳（#941）。経常利益は
    # IFRSに無く行なし。税引前利益は継続事業からの税引前利益
    # （非継続事業がある書類では日本基準と範囲が違う。基準は
    # 期間ごとに保持する）。売上総利益・販管費は費用の性質別
    # 表示の書類では行が無い。投資有価証券は表示がほぼ無く、
    # その他の金融資産（非流動）で補わない。営業債権及び
    # その他の債権・営業債務及びその他の債務は売上債権・
    # 仕入債務と意味が違うため別キーで受け、純粋な営業債権・
    # 営業債務の行だけを売上債権・仕入債務側に入れる。
    # 合算項目（利息・配当の受取額・利息支払額・法人税支払額）
    # は AGGREGATE_ELEMENTS 側に置く。
    "gross_profit": ("jpigp_cor:GrossProfitIFRS",),
    "selling_general_administrative_expenses": (
        "jpigp_cor:SellingGeneralAndAdministrativeExpensesIFRS",),
    "profit_before_tax": ("jpigp_cor:ProfitLossBeforeTaxIFRS",),
    "income_taxes": ("jpigp_cor:IncomeTaxExpenseIFRS",),
    "profit_attributable_to_noncontrolling_interests": (
        "jpigp_cor:ProfitLossAttributableTo"
        "NonControllingInterestsIFRS",),
    "comprehensive_income": ("jpigp_cor:ComprehensiveIncomeIFRS",),
    "current_assets": ("jpigp_cor:CurrentAssetsIFRS",),
    "current_liabilities": ("jpigp_cor:TotalCurrentLiabilitiesIFRS",),
    "inventories": ("jpigp_cor:InventoriesCAIFRS",),
    "trade_receivables": ("jpigp_cor:TradeReceivablesCAIFRS",),
    "trade_payables": ("jpigp_cor:TradePayablesCLIFRS",),
    "trade_and_other_receivables": (
        "jpigp_cor:TradeAndOtherReceivablesCAIFRS",),
    "trade_and_other_payables": (
        "jpigp_cor:TradeAndOtherPayablesCLIFRS",),
    "property_plant_and_equipment": (
        "jpigp_cor:PropertyPlantAndEquipmentIFRS",),
    "investment_securities": (
        "jpigp_cor:InvestmentSecuritiesNCAIFRS",),
    "noncontrolling_interests": (
        "jpigp_cor:NonControllingInterestsIFRS",),
    "retained_earnings": ("jpigp_cor:RetainedEarningsIFRS",),
    "retirement_benefit_liability": (
        "jpigp_cor:RetirementBenefitLiabilityNCLIFRS",),
    "treasury_stock_purchase": (
        "jpigp_cor:PaymentsForPurchaseOfTreasurySharesFinCFIFRS",),
    "proceeds_from_share_issuance": (
        "jpigp_cor:ProceedsFromIssuanceOfSharesFinCFIFRS",),
}

# 合算で組み立てる項目（#941）。項目キー→会計基準→表現の列
# （優先順）。表現は（必須要素, グループ列）で、必須要素の
# どれか1つでも行があればその表現を採用し、グループごとに
# 候補（優先順）の最初の行を取って合算する。内訳行が「－」の
# グループは0として合算し、採用した表現の行がすべて「－」
# なら値なし（行あり）。どの表現も採用できなければ行なし。
# 合計行と内訳行が併記される書類で二重計上しないよう、合計行
# の表現を内訳合算より優先するか、内訳の必須要素で表現を
# 切り替える。
AGGREGATE_ELEMENTS = {
    # 棚卸資産（日本基準）: 合計行があればそれが正。無ければ
    # 商品及び製品（商品／製品）＋仕掛品＋原材料及び貯蔵品
    # （原材料／貯蔵品）＋販売用不動産（仕掛販売用不動産・
    # 建設業表示を含む。不動産事業の棚卸資産に相当するため）。
    "inventories": {
        "japanese": (
            (("jppfs_cor:Inventories",),
             (("jppfs_cor:Inventories",),)),
            (("jppfs_cor:MerchandiseAndFinishedGoods",
              "jppfs_cor:Merchandise", "jppfs_cor:FinishedGoods",
              "jppfs_cor:WorkInProcess",
              "jppfs_cor:RawMaterialsAndSupplies",
              "jppfs_cor:RawMaterials", "jppfs_cor:Supplies",
              "jppfs_cor:RealEstateForSale",
              "jppfs_cor:RealEstateForSaleInProcess",
              "jppfs_cor:RealEstateForSaleCNS"),
             (("jppfs_cor:MerchandiseAndFinishedGoods",
               "jppfs_cor:Merchandise", "jppfs_cor:FinishedGoods"),
              ("jppfs_cor:WorkInProcess",),
              ("jppfs_cor:RawMaterialsAndSupplies",
               "jppfs_cor:RawMaterials", "jppfs_cor:Supplies"),
              ("jppfs_cor:RealEstateForSale",),
              ("jppfs_cor:RealEstateForSaleInProcess",),
              ("jppfs_cor:RealEstateForSaleCNS",))),
        ),
    },
    # 売上債権（日本基準）: 受取手形＋売掛金＋電子記録債権
    # （営業）。契約資産は含めない。内訳が無ければ合計行＋
    # 電子記録債権。受取手形・売掛金及び契約資産の合計行しか
    # 無い書類では契約資産込みの合計行を使う。建設業の
    # 受取手形・完成工事未収入金等は合計行として使う。
    "trade_receivables": {
        "japanese": (
            (("jppfs_cor:NotesReceivableTrade",
              "jppfs_cor:AccountsReceivableTrade"),
             (("jppfs_cor:NotesReceivableTrade",),
              ("jppfs_cor:AccountsReceivableTrade",),
              ("jppfs_cor:AccountsReceivableFromCompleted"
               "ConstructionContractsCNS",),
              ("jppfs_cor:ElectronicallyRecordedMonetaryClaims"
               "OperatingCA",))),
            (("jppfs_cor:NotesAndAccountsReceivableTrade",),
             (("jppfs_cor:NotesAndAccountsReceivableTrade",),
              ("jppfs_cor:ElectronicallyRecordedMonetaryClaims"
               "OperatingCA",))),
            (("jppfs_cor:NotesAndAccountsReceivableTradeAnd"
              "ContractAssets",),
             (("jppfs_cor:NotesAndAccountsReceivableTradeAnd"
               "ContractAssets",),
              ("jppfs_cor:ElectronicallyRecordedMonetaryClaims"
               "OperatingCA",))),
            (("jppfs_cor:NotesReceivableAccountsReceivableFrom"
              "CompletedConstructionContractsAndOtherCNS",),
             (("jppfs_cor:NotesReceivableAccountsReceivableFrom"
               "CompletedConstructionContractsAndOtherCNS",),
              ("jppfs_cor:ElectronicallyRecordedMonetaryClaims"
               "OperatingCA",))),
        ),
    },
    # 仕入債務（日本基準）: 支払手形＋買掛金＋電子記録債務
    # （営業）。内訳が無ければ合計行＋電子記録債務。建設業の
    # 支払手形・工事未払金等は合計行として使う。
    "trade_payables": {
        "japanese": (
            (("jppfs_cor:NotesPayableTrade",
              "jppfs_cor:AccountsPayableTrade"),
             (("jppfs_cor:NotesPayableTrade",),
              ("jppfs_cor:AccountsPayableTrade",),
              ("jppfs_cor:ElectronicallyRecordedObligations"
               "OperatingCL",))),
            (("jppfs_cor:NotesAndAccountsPayableTrade",),
             (("jppfs_cor:NotesAndAccountsPayableTrade",),
              ("jppfs_cor:ElectronicallyRecordedObligations"
               "OperatingCL",))),
            (("jppfs_cor:NotesPayableAccountsPayableForConstruction"
              "ContractsAndOtherCNS",
              "jppfs_cor:NotesPayableAccountsPayableForConstruction"
              "ContractsCNS"),
             (("jppfs_cor:NotesPayableAccountsPayableForConstruction"
               "ContractsAndOtherCNS",
               "jppfs_cor:NotesPayableAccountsPayableForConstruction"
               "ContractsCNS"),
              ("jppfs_cor:ElectronicallyRecordedObligations"
               "OperatingCL",))),
        ),
    },
    # 法人税支払額: 支払行（「支払額又は還付額（△は支払）」も
    # 同じ符号）と還付行が別にある書類は純額にする。
    "income_taxes_paid": {
        "japanese": (
            (("jppfs_cor:IncomeTaxesPaidOpeCF",
              "jppfs_cor:IncomeTaxesPaidRefundOpeCF",
              "jppfs_cor:IncomeTaxesRefundOpeCF"),
             (("jppfs_cor:IncomeTaxesPaidOpeCF",
               "jppfs_cor:IncomeTaxesPaidRefundOpeCF"),
              ("jppfs_cor:IncomeTaxesRefundOpeCF",))),
        ),
        "ifrs": (
            (("jpigp_cor:IncomeTaxesPaidOpeCFIFRS",
              "jpigp_cor:IncomeTaxesRefundPaidOpeCFIFRS",
              "jpigp_cor:IncomeTaxesRefundOpeCFIFRS"),
             (("jpigp_cor:IncomeTaxesPaidOpeCFIFRS",
               "jpigp_cor:IncomeTaxesRefundPaidOpeCFIFRS"),
              ("jpigp_cor:IncomeTaxesRefundOpeCFIFRS",))),
        ),
    },
    # 株式発行収入（日本基準）: 通常の発行と新株予約権の行使に
    # よる発行が別行のため合算する。非支配株主からの払込みは
    # 子会社の発行のため含めない。
    "proceeds_from_share_issuance": {
        "japanese": (
            (("jppfs_cor:ProceedsFromIssuanceOfCommonStockFinCF",
              "jppfs_cor:ProceedsFromIssuanceOfStockResultingFrom"
              "ExerciseOfSubscriptionRightsToSharesFinCF"),
             (("jppfs_cor:ProceedsFromIssuanceOfCommonStockFinCF",),
              ("jppfs_cor:ProceedsFromIssuanceOfStockResultingFrom"
               "ExerciseOfSubscriptionRightsToSharesFinCF",))),
        ),
    },
    # 利息・配当の受取額（IFRS）: 合算行があればそれが正。
    # 無ければ利息と配当の分離表示を合算する。
    "interest_and_dividends_received": {
        "ifrs": (
            (("jpigp_cor:InterestAndDividendsReceivedOpeCFIFRS",),
             (("jpigp_cor:InterestAndDividendsReceivedOpeCFIFRS",),)),
            (("jpigp_cor:InterestReceivedOpeCFIFRS",
              "jpigp_cor:DividendsReceivedOpeCFIFRS"),
             (("jpigp_cor:InterestReceivedOpeCFIFRS",),
              ("jpigp_cor:DividendsReceivedOpeCFIFRS",))),
        ),
    },
    # 利息支払額（IFRS）: 営業・財務のどちらに表示しても合算
    # する（表示区分の選択で項目の意味を変えない）。
    "interest_paid": {
        "ifrs": (
            (("jpigp_cor:InterestPaidOpeCFIFRS",
              "jpigp_cor:InterestPaidFinCFIFRS"),
             (("jpigp_cor:InterestPaidOpeCFIFRS",),
              ("jpigp_cor:InterestPaidFinCFIFRS",))),
        ),
    },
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

# 定性情報の項目キー（#541、#943で文章ブロックまで拡張）。
# 大株主・従業員・所有者別状況は文面と構造化行を1項目として
# 数える。AI文脈へ供給するのは従来の5項目だけで、新項目は
# 蓄積のみ（供給は SUPPLIED_QUALITATIVE_ITEM_KEYS で分ける）。
QUALITATIVE_ITEM_KEYS = (
    "dividend_policy",
    "business_description",
    "major_shareholders",
    "shareholding_by_category",
    "business_policy",
    "business_risks",
    "management_analysis",
    "sustainability",
    "corporate_governance",
    "affiliated_entities",
    "capital_expenditures_overview",
    "research_and_development_activities",
    "critical_contracts",
    "subsequent_events",
    "subsequent_events_nonconsolidated",
    "employees",
    "research_and_development_expenses",
)

# AI文脈へ供給する定性情報の項目キー（#541の5項目＋#951で
# 事業等のリスク・MD&A）。蓄積対象を広げても文脈の文字数を
# 圧迫しないよう、供給はこの明示リストに限る（#943）。
SUPPLIED_QUALITATIVE_ITEM_KEYS = (
    "dividend_policy",
    "business_description",
    "major_shareholders",
    "shareholding_by_category",
    "business_policy",
    "business_risks",
    "management_analysis",
)

# 定性情報の項目キー→テキストブロックの要素ID（標準タグ。
# 会社拡張タグには依存しない）。#541の5項目は2026-12-19に
# 4社の最新有報CSVで、#943の文章ブロックは2026-12-31に
# 最新有報の標本60件（日本基準51件・IFRS9件）で実物確認済み。
# コンテキストは FilingDateInstant（後発事象の注記だけ
# CurrentYearDuration）。後発事象は連結注記・単体注記で
# 文面が違う書類が多いため別項目キーで持ち、IFRSの連結注記
# タグは連結分（subsequent_events）に入れる。従業員の状況の
# 文面は employees 項目の text として持つ。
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

# 後発事象のIFRS連結注記タグ（#943、標本のIFRS9件すべてに
# あり）。連結分として subsequent_events に入れる。
SUBSEQUENT_EVENTS_IFRS_ELEMENT = (
    "jpigp_cor:NotesSubsequentEventsConsolidated"
    "FinancialStatementsIFRSTextBlock")

# 従業員の構造化行の項目キー→（要素ID, コンテキスト, 単位）
# （#943、実物確認済み）。従業員数は連結（メンバーなし）と
# 単体（NonConsolidatedMember）の両方を持ち、セグメント別行
# は拾わない。平均年齢・平均勤続年数・平均年間給与と人的
# 資本の指標は提出会社（単体）の行。年・月の両タグがある
# 場合は年を正とし、月も保持する。割合は pure の小数
# （0.12 = 12%）。
EMPLOYEE_ELEMENTS = {
    "consolidated_number_of_employees": (
        "jpcrp_cor:NumberOfEmployees",
        "CurrentYearInstant", "pure"),
    "nonconsolidated_number_of_employees": (
        "jpcrp_cor:NumberOfEmployees",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
    "average_age_years": (
        "jpcrp_cor:AverageAgeYearsInformationAboutReportingCompany"
        "InformationAboutEmployees",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
    "average_age_months": (
        "jpcrp_cor:AverageAgeMonthsInformationAboutReportingCompany"
        "InformationAboutEmployees",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
    "average_length_of_service_years": (
        "jpcrp_cor:AverageLengthOfServiceYearsInformationAbout"
        "ReportingCompanyInformationAboutEmployees",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
    "average_length_of_service_months": (
        "jpcrp_cor:AverageLengthOfServiceMonthsInformationAbout"
        "ReportingCompanyInformationAboutEmployees",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
    "average_annual_salary": (
        "jpcrp_cor:AverageAnnualSalaryInformationAbout"
        "ReportingCompanyInformationAboutEmployees",
        "CurrentYearInstant_NonConsolidatedMember", "JPY"),
    "female_manager_ratio": (
        "jpcrp_cor:RatioOfFemaleEmployeesInManagerialPositions"
        "MetricsOfReportingCompany",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
    "wage_gap_all_employees": (
        "jpcrp_cor:AllEmployeesDifferencesInWagesBetweenMaleAnd"
        "FemaleEmployeesMetricsOfReportingCompany",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
    "wage_gap_regular_employees": (
        "jpcrp_cor:RegularEmployeesDifferencesInWagesBetween"
        "MaleAndFemaleEmployeesMetricsOfReportingCompany",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
    "wage_gap_nonregular_employees": (
        "jpcrp_cor:NonRegularEmployeesDifferencesInWagesBetween"
        "MaleAndFemaleEmployeesMetricsOfReportingCompany",
        "CurrentYearInstant_NonConsolidatedMember", "pure"),
}

# 所有者別状況の構造化行（#943、実物確認済み）。コンテキスト
# は普通株式メンバー（CurrentYearInstant_OrdinaryShareMember）。
# 区分ごとの所有株式数（単元、単位 pure）と割合（単位 pure
# の小数。0.25 = 25%）を持ち、合計は単元だけがある。
SHAREHOLDING_CATEGORY_CONTEXT = \
    "CurrentYearInstant_OrdinaryShareMember"
SHAREHOLDING_CATEGORIES = (
    ("national_and_local_governments",
     "NumberOfSharesHeldNumberOfUnits"
     "NationalAndLocalGovernments",
     "PercentageOfShareholdingsNationalAndLocalGovernments"),
    ("financial_institutions",
     "NumberOfSharesHeldNumberOfUnitsFinancialInstitutions",
     "PercentageOfShareholdingsFinancialInstitutions"),
    ("financial_service_providers",
     "NumberOfSharesHeldNumberOfUnitsFinancialServiceProviders",
     "PercentageOfShareholdingsFinancialServiceProviders"),
    ("other_corporations",
     "NumberOfSharesHeldNumberOfUnitsOtherCorporations",
     "PercentageOfShareholdingsOtherCorporations"),
    ("foreign_non_individuals",
     "NumberOfSharesHeldNumberOfUnits"
     "ForeignInvestorsOtherThanIndividuals",
     "PercentageOfShareholdingsForeignersOtherThanIndividuals"),
    ("foreign_individuals",
     "NumberOfSharesHeldNumberOfUnitsForeignIndividualInvestors",
     "PercentageOfShareholdingsForeignIndividuals"),
    ("individuals_and_others",
     "NumberOfSharesHeldNumberOfUnitsIndividualsAndOthers",
     "PercentageOfShareholdingsIndividualsAndOthers"),
    ("total", "NumberOfSharesHeldNumberOfUnitsTotal", None),
)
SHAREHOLDING_UNIT_ELEMENTS = {
    "unit_shares": (
        "jpcrp_cor:NumberOfSharesConstitutingOneUnit", "shares"),
    "shares_less_than_one_unit": (
        "jpcrp_cor:NumberOfSharesHeldSharesLessThanOneUnit",
        "shares"),
}

# 研究開発費の候補（優先順、#943、実物確認済み）。研究開発
# 活動の行が連結総額で、IFRS書類にも同じ標準タグがある。
# 無い書類では一般管理費及び当期製造費用に含まれる研究
# 開発費の行で補う。販管費内の研究開発費
# （ResearchAndDevelopmentExpensesSGA）は範囲が違うため
# 使わない。出所は source として併せて保持する。
RESEARCH_AND_DEVELOPMENT_ELEMENTS = (
    ("activities",
     "jpcrp_cor:ResearchAndDevelopmentExpenses"
     "ResearchAndDevelopmentActivities"),
    ("included_in_general_and_administrative_and_manufacturing",
     "jpcrp_cor:ResearchAndDevelopmentExpensesIncludedIn"
     "GeneralAndAdministrativeExpensesAndManufacturingCost"
     "ForCurrentPeriod"),
)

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
# 版8（#942）のセグメント別外部顧客向け売上高、版9（#941）の
# 損益・貸借・キャッシュフローの内訳、版10（#943）の文章
# ブロック・従業員・所有者別構造化・研究開発費・特別損益も
# 両基準に及ぶため、同じく基準によらず stale にして
# 過去分を再抽出する。
EXTRACTION_MAPPING_VERSION = 10
