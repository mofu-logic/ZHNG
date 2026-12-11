"""EDINET書類CSV（type=5）からの財務項目の抽出（Issue #432）。

純粋関数のみを置く。項目キー→要素IDの対応表もここが正で、
期間の組み立て（edinet_financial_periods）と表示
（core/ai_edinet_financials）が項目キーを共有する。
"""

import csv
import io
import zipfile

# 項目キー→要素ID。1年内償還予定社債は実物CSVで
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

_ELEMENT_ITEMS = {element: key for key, element in ITEM_ELEMENTS.items()}


_CSV_HEADER = ["要素ID", "項目名", "コンテキストID", "相対年度",
               "連結・個別", "期間・時点", "ユニットID", "単位", "値"]

_CONTEXT_PERIODS = {
    "CurrentYearDuration": "current",
    "CurrentYearInstant": "current",
    "Prior1YearDuration": "prior",
    "Prior1YearInstant": "prior",
    "InterimDuration": "current",
    "InterimInstant": "current",
    "Prior1InterimDuration": "prior",
    "Prior1InterimInstant": "prior",
}


def parse_financial_csv(content):
    """書類CSV（type=5の本体）から財務項目を抽出する純粋関数。

    連結行があれば連結だけを使い、無ければ単体を使う（混ぜない）。
    値「－」は行ありの None、行自体が無い項目は absent_items に
    入れる（有利子負債の「行なし」を0や取得失敗と区別するため）。
    """
    try:
        text = content.decode("utf-16")
    except (UnicodeDecodeError, AttributeError) as e:
        raise ValueError(
            "書類CSVをUTF-16として読み取れませんでした") from e
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    if not rows or [cell.strip() for cell in rows[0]] != _CSV_HEADER:
        raise ValueError("書類CSVのヘッダが想定の形式ではありません")
    # (basis, period, item) -> 値。重複行は排除し、食い違う重複は失敗。
    found = {}
    has_ifrs = False
    for row in rows[1:]:
        if not row or not any(cell.strip() for cell in row):
            continue
        if len(row) < len(_CSV_HEADER):
            raise ValueError("書類CSVの行の列数が不足しています")
        element, context, unit, value = row[0], row[2], row[6], row[8]
        if element.startswith("jpigp_cor:"):
            has_ifrs = True
        item = _ELEMENT_ITEMS.get(element)
        if item is None or unit != "JPY":
            continue
        basis, period = _context_basis_period(context)
        if basis is None:
            continue
        parsed = _parse_value(value)
        key = (basis, period, item)
        if key in found and found[key] != parsed:
            raise ValueError(
                f"書類CSVに値の食い違う重複行があります（{element}）")
        found[key] = parsed
    if any(basis == "consolidated" for basis, _, _ in found):
        basis = "consolidated"
    elif found:
        basis = "non_consolidated"
    else:
        basis = None
    result = {
        "accounting_standard": (
            "japanese" if found else "ifrs" if has_ifrs else "unknown"),
        "basis": basis,
    }
    for period in ("current", "prior"):
        values = {}
        absent = []
        for item in ITEM_ELEMENTS:
            key = (basis, period, item)
            if basis is not None and key in found:
                values[item] = found[key]
            else:
                values[item] = None
                absent.append(item)
        result[period] = values
        result["absent_items" if period == "current"
               else "prior_absent_items"] = absent
    return result


def _context_basis_period(context):
    """コンテキストIDから（連結・単体, 当期・前期）を返す。

    セグメント別（_...Member 接尾辞）は除く。ただし
    NonConsolidatedMember は単体の印として扱う。
    """
    base, _, suffix = context.partition("_")
    period = _CONTEXT_PERIODS.get(base)
    if period is None:
        return None, None
    if not suffix:
        return "consolidated", period
    if suffix == "NonConsolidatedMember":
        return "non_consolidated", period
    return None, None


def _parse_value(value):
    text = value.strip()
    if text in ("－", "-", ""):
        return None
    try:
        return int(text.replace(",", ""))
    except ValueError as e:
        raise ValueError("書類CSVの値が数値ではありません") from e


def extract_main_csv(zip_bytes):
    """type=5のZIPから本体CSVを取り出す純粋関数。

    本体はファイル名に -asr-（有報）／-ssr-（半期）を含むもの。
    無ければ最大のCSVを使う。
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as e:
        raise ValueError("書類の取得結果がZIPではありません") from e
    names = [name for name in archive.namelist()
             if name.lower().endswith(".csv")]
    if not names:
        raise ValueError("書類の取得結果にCSVが含まれていません")
    main = [name for name in names
            if "-asr-" in name or "-ssr-" in name]
    chosen = main[0] if main else max(
        names, key=lambda name: archive.getinfo(name).file_size)
    return archive.read(chosen)
