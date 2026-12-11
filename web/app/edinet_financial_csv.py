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

# コンテキストIDは年度系（有報）と中間期系（半期）の2系統ある。
# 半期CSVには貸借対照表の比較列として前期末（Prior1YearInstant）も
# 現れるため、両系統を同じ prior に潰すと、前期末と前中間期末という
# 別の時点の値が重複として衝突する（実物確認済み 2026-12-11）。
# 当期コンテキストで系統を決め、prior は同じ系統だけから取る。
_CONTEXT_FAMILIES = {
    "annual": {
        "CurrentYearDuration": "current",
        "CurrentYearInstant": "current",
        "Prior1YearDuration": "prior",
        "Prior1YearInstant": "prior",
    },
    "interim": {
        "InterimDuration": "current",
        "InterimInstant": "current",
        "Prior1InterimDuration": "prior",
        "Prior1InterimInstant": "prior",
    },
}

_CONTEXT_FAMILY = {
    context: family
    for family, periods in _CONTEXT_FAMILIES.items()
    for context in periods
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
    # 対象行を集め、系統（年度／中間期）を決めてから抽出する。
    candidates = []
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
        basis, base = _context_basis(context)
        if basis is None:
            continue
        candidates.append((element, item, basis, base, value))
    family = _document_family(candidates)
    # (basis, period, item) -> 値。重複行は排除し、食い違う重複は失敗。
    found = {}
    for element, item, basis, base, value in candidates:
        if _CONTEXT_FAMILY[base] != family:
            continue
        period = _CONTEXT_FAMILIES[family][base]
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


def _context_basis(context):
    """コンテキストIDから（連結・単体, 系統判定に使う基底）を返す。

    セグメント別（_...Member 接尾辞）は除く。ただし
    NonConsolidatedMember は単体の印として扱う。対象外の
    コンテキスト（前々期末など）は基底を None にする。
    """
    base, _, suffix = context.partition("_")
    if base not in _CONTEXT_FAMILY:
        return None, None
    if not suffix:
        return "consolidated", base
    if suffix == "NonConsolidatedMember":
        return "non_consolidated", base
    return None, None


def _document_family(candidates):
    """対象行から書類の系統（annual／interim）を決める。

    当期コンテキストのある系統を正とし、別系統の行（半期CSVの
    前期末など）は抽出に使わない。当期の両系統が混在する場合や、
    当期が無く両系統の前期だけがある場合は、どちらを正とするか
    決められないため失敗させる。対象行が無ければ None。
    """
    families = {_CONTEXT_FAMILY[base]
                for _, _, _, base, _ in candidates}
    current_families = {
        _CONTEXT_FAMILY[base]
        for _, _, _, base, _ in candidates
        if _CONTEXT_FAMILIES[_CONTEXT_FAMILY[base]][base] == "current"}
    if len(current_families) == 1:
        return current_families.pop()
    if len(families) <= 1:
        return families.pop() if families else None
    raise ValueError(
        "書類CSVに年度と中間期のコンテキストが混在しています")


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
