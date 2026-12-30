"""EDINET書類CSV（type=5）からの財務項目の抽出（Issue #432、#437）。

純粋関数のみを置く。項目キーと候補要素IDの対応表は
edinet_financial_items が正。

会計基準の判定は書類CSV内のDEI行
（jpdei_cor:AccountingStandardsDEI）を正とする。IFRS有報には
単体（日本基準）の財務諸表が同居するため、DEIがIFRSの書類では
jpigp_cor系の連結行だけを対象にし、単体行を拾わない。DEIが
無い・未知の値のときだけタグ体系へフォールバックする。
"""

import csv
import io
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation

from app.edinet_financial_items import (
    AGGREGATE_ELEMENTS,
    DEFAULT_ITEM_UNIT,
    DIVIDEND_ITEM_KEYS,
    IFRS_ELEMENTS,
    IFRS_EXTENSION_LOCAL_NAMES,
    ITEM_ELEMENTS,
    ITEM_KEYS,
    ITEM_UNITS,
)
from app.edinet_qualitative_csv import parse_qualitative
from app.edinet_segment_csv import parse_segment_sales


def _candidate_index(elements_by_item):
    """要素ID→（項目キー, 候補の優先順位）の逆引きを作る。"""
    index = {}
    for item, elements in elements_by_item.items():
        for rank, element in enumerate(elements):
            index[element] = (item, rank)
    return index


_JAPANESE_CANDIDATES = _candidate_index(
    {item: (element,) for item, element in ITEM_ELEMENTS.items()})
_IFRS_CANDIDATES = _candidate_index(IFRS_ELEMENTS)

# 合算項目の要素ID→（項目キー, 会計基準, 順位）。順位は単一行
# 候補と衝突しない大きな値にし、項目値の解決は要素値から
# _aggregate_value で行う（#941）。
_AGGREGATE_RANK_BASE = 1000


def _aggregate_index():
    index = {}
    for item, by_standard in AGGREGATE_ELEMENTS.items():
        for standard, representations in by_standard.items():
            elements = []
            for required, groups in representations:
                for element in (*required,
                                *(e for group in groups for e in group)):
                    if element not in elements:
                        elements.append(element)
            for offset, element in enumerate(elements):
                index[element] = (item, standard,
                                  _AGGREGATE_RANK_BASE + offset)
    return index


_AGGREGATE_CANDIDATES = _aggregate_index()

# DEI行の要素ID→結果キー。期間の正はインデックスの対象期間
# （半期報告書では通期範囲）ではなくDEIの実期間（Issue #437）。
_DEI_DATE_KEYS = {
    "jpdei_cor:CurrentFiscalYearStartDateDEI": "period_start",
    "jpdei_cor:CurrentPeriodEndDateDEI": "period_end",
    "jpdei_cor:PreviousFiscalYearStartDateDEI": "prior_period_start",
    "jpdei_cor:ComparativePeriodEndDateDEI": "prior_period_end",
}

_DEI_STANDARDS = {
    "IFRS": "ifrs",
    "Japan GAAP": "japanese",
    "US GAAP": "us_gaap",
}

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

# 1株配当の5年窓（#523）。有報の経営指標等の表は当期＋過去4期を
# 持つため、配当2項目だけ過去2〜4期のコンテキストも拾う。他の
# 項目の過去期行は当期・前期の抽出に使わない。
_DIVIDEND_WINDOW_YEARS = {
    "CurrentYearDuration": 0,
    "Prior1YearDuration": 1,
    "Prior2YearDuration": 2,
    "Prior3YearDuration": 3,
    "Prior4YearDuration": 4,
}


def parse_financial_csv(content):
    """書類CSV（type=5の本体）から財務項目を抽出する純粋関数。

    会計基準はDEI行を正とし、基準ごとの候補タグ表で抽出する。
    日本基準では連結行があれば連結だけを使い、無ければ単体を
    使う（混ぜない）。IFRSでは連結行だけを使い、同居する単体
    （日本基準）行は拾わない。発行済株式総数と1株配当だけは例外で、
    提出会社（単体）の経営指標等の表の単体行を正として連結期間でも
    拾う（#472、#523修正。配当は単体行が無い期間だけ接尾辞なしの
    行で補い、単体行の「－」は無配として確定する）。米国基準等で
    連結が取れない書類は単体で補わず全項目を行なしにする。値「－」は行ありの None、
    行自体が無い項目は absent_items に入れる（有利子負債の
    「行なし」を0や取得失敗と区別するため）。当期・前期の実期間
    （DEI行、無ければ None）も併せて返す。有報では1株配当の
    5年窓（当期＋過去4期、古い順）を dividend_window に併せて
    返し、半期報告書では空listにする（#523）。定性情報4件
    （配当政策・事業の内容・大株主・所有者別状況・経営方針）は
    qualitative に併せて返し、半期報告書では全項目を行なしに
    する（#541）。評価・換算差額等は日本基準だけ抽出し、IFRSでは
    行なしにする（親会社帰属持分へ足さない、#585）。自己株式数は
    両基準で同じタグのメンバーなし合計行だけを拾い、連結期間でも
    拾う（所有者別行はメンバー付きのため除かれる、#585）。
    セグメント別外部顧客向け売上高は segment_sales に当期・前期分
    を併せて返す（#942。形と種別の定義は edinet_segment_csv）。
    損益・貸借・キャッシュフローの内訳（#941）のうち合計行が
    無い書類が多い項目（日本基準の棚卸資産・売上債権・仕入
    債務、法人税支払額、株式発行収入、IFRSの利息・配当の
    受取額・利息支払額）は、対応表（AGGREGATE_ELEMENTS）の
    表現に従って内訳行を合算する。自己株式取得額・株式発行
    収入の行なしは0で埋めず absent_items に入れる。
    """
    rows = _read_rows(content)
    dei_standard, dei_dates = _read_dei(rows)
    japanese, ifrs = _collect_candidates(rows)
    standard = dei_standard or _fallback_standard(japanese, ifrs)
    candidates = {"japanese": japanese, "ifrs": ifrs}.get(standard, [])
    family = _document_family(candidates)
    found, found_elements = _extract_values(candidates, family)
    basis = _basis_of(standard, found, found_elements)
    result = {"accounting_standard": standard, "basis": basis,
              **dei_dates}
    for period in ("current", "prior"):
        values, absent = _period_values(
            found, found_elements, basis, period, standard)
        result[period] = values
        result["absent_items" if period == "current"
               else "prior_absent_items"] = absent
    result["dividend_window"] = _dividend_window(
        candidates, family, basis)
    result["qualitative"] = parse_qualitative(rows, family)
    result["segment_sales"] = parse_segment_sales(
        rows, family, standard, basis)
    return result


def _dividend_window(candidates, family, basis):
    """有報の1株配当5年窓を古い順のlistにする（#523）。

    配当は提出会社（単体）の表の単体行を正とし、単体行が無い
    年度だけ接尾辞なしの行で補う（#523修正。単体行の「－」は
    無配として確定し補わない）。窓の当期・前期は current /
    prior の値と一致する。値「－」は行ありの None、行自体が
    無い項目は absent_items に入れる。同一コンテキストで値が
    食い違う重複は抽出を失敗させる。半期報告書と系統の
    決まらない書類では空list。連結・単体の別が決まらない書類
    （米国基準等）では全年度を行なしにする。
    """
    if family != "annual":
        return []
    found = {}
    if basis is not None:
        for element, item, _rank, row_basis, base, value in candidates:
            if item not in DIVIDEND_ITEM_KEYS:
                continue
            years_ago = _DIVIDEND_WINDOW_YEARS.get(base)
            if years_ago is None:
                continue
            parsed = _parse_value(value, item)
            key = (years_ago, item, row_basis)
            if key in found and found[key] != parsed:
                raise ValueError(
                    "書類CSVに値の食い違う重複行があります"
                    f"（{element}）")
            found[key] = parsed
    window = []
    for years_ago in (4, 3, 2, 1, 0):
        entry = {"years_ago": years_ago, "absent_items": []}
        for item in DIVIDEND_ITEM_KEYS:
            # 単体行があればそれが正（「－」含む）。無い年度だけ
            # 接尾辞なしの行で補う。
            key = (years_ago, item, "non_consolidated")
            if key not in found:
                key = (years_ago, item, "consolidated")
            if key in found:
                entry[item] = found[key]
            else:
                entry[item] = None
                entry["absent_items"].append(item)
        window.append(entry)
    return window


def _read_rows(content):
    try:
        text = content.decode("utf-16")
    except (UnicodeDecodeError, AttributeError) as e:
        raise ValueError(
            "書類CSVをUTF-16として読み取れませんでした") from e
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    if not rows or [cell.strip() for cell in rows[0]] != _CSV_HEADER:
        raise ValueError("書類CSVのヘッダが想定の形式ではありません")
    body = []
    for row in rows[1:]:
        if not row or not any(cell.strip() for cell in row):
            continue
        if len(row) < len(_CSV_HEADER):
            raise ValueError("書類CSVの行の列数が不足しています")
        body.append(row)
    return body


def _read_dei(rows):
    """DEI行から会計基準（未知の値は None）と実期間を読む。"""
    standard = None
    dates = {key: None for key in _DEI_DATE_KEYS.values()}
    for row in rows:
        element, value = row[0], row[8].strip()
        if element == "jpdei_cor:AccountingStandardsDEI":
            standard = _DEI_STANDARDS.get(value)
        elif element in _DEI_DATE_KEYS:
            dates[_DEI_DATE_KEYS[element]] = _parse_date(value)
    return standard, dates


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _collect_candidates(rows):
    """基準ごとの候補行を集める（要素ID, 項目, 順位, 連結・単体,
    コンテキスト基底, 値）。セグメント別行と、項目の期待単位
    （円／円・株／株）に合わない行は除く。発行済株式総数・
    自己株式数と1株配当は両基準で同じ要素IDのため両方の候補に
    入れる（#472、#523、#585）。"""
    japanese, ifrs = [], []
    for row in rows:
        element, context, unit, value = row[0], row[2], row[6], row[8]
        basis, base = _context_basis(context)
        if basis is None:
            continue
        matched = False
        for candidates, target in ((_JAPANESE_CANDIDATES, japanese),
                                   (_IFRS_CANDIDATES, ifrs)):
            if element not in candidates:
                continue
            item, rank = candidates[element]
            if unit != ITEM_UNITS.get(item, DEFAULT_ITEM_UNIT):
                continue
            target.append((element, item, rank, basis, base, value))
            matched = True
        if element in _AGGREGATE_CANDIDATES \
                and unit == DEFAULT_ITEM_UNIT:
            item, standard, rank = _AGGREGATE_CANDIDATES[element]
            target = japanese if standard == "japanese" else ifrs
            target.append((element, item, rank, basis, base, value))
            matched = True
        if not matched and basis == "consolidated" \
                and unit == DEFAULT_ITEM_UNIT:
            candidate = _extension_candidate(element)
            if candidate is not None:
                item, rank = candidate
                ifrs.append((element, item, rank, basis, base, value))
    return japanese, ifrs


def _extension_candidate(element):
    """会社拡張タグ候補なら（項目, 標準タグの次の順位）を返す。

    照合はローカル名の完全一致に限る（部分一致はしない）。
    """
    _, _, local_name = element.partition(":")
    for item, local_names in IFRS_EXTENSION_LOCAL_NAMES.items():
        if local_name in local_names:
            rank = len(IFRS_ELEMENTS[item]) + \
                local_names.index(local_name)
            return item, rank
    return None


# 両基準で同じ要素IDの項目。タグ体系による基準判定の材料に
# ならない（発行済株式総数 #472、1株配当 #523、自己株式数 #585）。
_SHARED_ITEMS = {"issued_shares", "treasury_shares",
                 *DIVIDEND_ITEM_KEYS}


def _has_consolidated(candidates):
    # 配当の過去期行（窓だけのコンテキスト）と両基準共通の項目は
    # 基準・系統の判定に使わない（#523）。
    return any(basis == "consolidated" and base in _CONTEXT_FAMILY
               and item not in _SHARED_ITEMS
               for _, item, _, basis, base, _ in candidates)


def _fallback_standard(japanese, ifrs):
    """DEIが無い・未知のときのタグ体系による判定。

    連結の日本基準行があれば日本基準、無くて連結のIFRS行が
    あればIFRS（IFRS有報の単体日本基準行に引きずられない）。
    連結がどちらも無ければ単体の日本基準、対象行が無ければ
    unknown。
    """
    if _has_consolidated(japanese):
        return "japanese"
    if _has_consolidated(ifrs):
        return "ifrs"
    if any(base in _CONTEXT_FAMILY and item not in _SHARED_ITEMS
           for _, item, _, _, base, _ in japanese):
        return "japanese"
    return "unknown"


def _extract_values(candidates, family):
    """(連結・単体, 当期・前期, 項目) -> 値と要素値を返す。

    同一候補内の重複行は排除し、値が食い違う重複は失敗させる
    （発行済株式総数も例外にしない。提出会社の表は1つだけ
    なので、同一コンテキストで値が食い違う重複は書類側の
    不整合として抽出を失敗させる）。
    候補同士の値の食い違いは優先順の高い候補を採用する。
    合算項目（順位が _AGGREGATE_RANK_BASE 以上）の要素は項目値
    へ直接入れず、要素値（連結・単体, 当期・前期, 要素ID）として
    返し、_aggregate_value で合算する（#941）。
    """
    by_candidate = {}
    found_elements = {}
    for element, item, rank, basis, base, value in candidates:
        if base not in _CONTEXT_FAMILY \
                or _CONTEXT_FAMILY[base] != family:
            continue
        period = _CONTEXT_FAMILIES[family][base]
        parsed = _parse_value(value, item)
        key = (basis, period, item, rank)
        if key in by_candidate:
            if by_candidate[key] != parsed:
                raise ValueError(
                    "書類CSVに値の食い違う重複行があります"
                    f"（{element}）")
            continue
        by_candidate[key] = parsed
        if rank >= _AGGREGATE_RANK_BASE:
            found_elements[(basis, period, element)] = parsed
    found = {}
    for (basis, period, item, rank), parsed in by_candidate.items():
        if rank >= _AGGREGATE_RANK_BASE:
            continue
        key = (basis, period, item)
        if key not in found or rank < found[key][0]:
            found[key] = (rank, parsed)
    return ({key: parsed for key, (_, parsed) in found.items()},
            found_elements)


def _basis_of(standard, found, found_elements):
    # 例外項目（発行済株式総数・自己株式数・配当）の接尾辞なし行は、書類の
    # 連結・単体の別を決める材料にしない（単体書類で配当の
    # 接尾辞なし行だけがある場合に連結と誤判定しないため）。
    # 合算項目の内訳行だけの書類でも連結・単体を決められるよう
    # 要素値も材料にする（#941）。
    if any(basis == "consolidated" and item not in _SHARED_ITEMS
           for basis, _, item in found) or any(
               basis == "consolidated"
               for basis, _, _ in found_elements):
        return "consolidated"
    if standard == "japanese" and (found or found_elements):
        return "non_consolidated"
    return None


def _period_values(found, found_elements, basis, period, standard):
    values, absent = {}, []
    for item in ITEM_KEYS:
        representations = AGGREGATE_ELEMENTS.get(item, {}).get(standard)
        if representations is not None and basis is not None:
            present, value = _aggregate_value(
                representations, found_elements, basis, period)
            values[item] = value
            if not present:
                absent.append(item)
            continue
        key = _value_key(found, basis, period, item)
        if key is not None:
            values[item] = found[key]
        else:
            values[item] = None
            absent.append(item)
    return values, absent


def _aggregate_value(representations, found_elements, basis, period):
    """合算項目の（行ありか, 値）を対応表の表現で解決する（#941）。

    必須要素の行がある最初の表現を採用し、グループごとに候補の
    最初の行を合算する。「－」のグループは0として合算し、採用
    した表現の行がすべて「－」なら値なし（行あり）。どの表現も
    採用できなければ行なし。
    """
    for required, groups in representations:
        if not any((basis, period, element) in found_elements
                   for element in required):
            continue
        total = 0
        has_value = False
        for group in groups:
            for element in group:
                key = (basis, period, element)
                if key not in found_elements:
                    continue
                if found_elements[key] is not None:
                    total += found_elements[key]
                    has_value = True
                break
        return True, total if has_value else None
    return False, None


def _value_key(found, basis, period, item):
    """期間の項目値を引くキーを返す（行が無ければ None）。

    発行済株式総数と1株配当は提出会社（単体）の表にしか無い
    ため、連結期間でも単体行を正とする例外（#472、#523修正）。
    配当は単体行が無い期間だけ接尾辞なしの行で補う（単体行の
    「－」は行ありとして確定し、補わない）。自己株式数は
    メンバーなし合計行（接尾辞なし）が正で、単体書類でもその行を
    拾い、無い場合だけ単体行で補う（#585）。
    """
    if basis is None:
        return None
    if item == "treasury_shares":
        for item_basis in ("consolidated", "non_consolidated"):
            key = (item_basis, period, item)
            if key in found:
                return key
        return None
    if item == "issued_shares":
        key = ("non_consolidated", period, item)
        return key if key in found else None
    if item in DIVIDEND_ITEM_KEYS:
        for item_basis in ("non_consolidated", "consolidated"):
            key = (item_basis, period, item)
            if key in found:
                return key
        return None
    key = (basis, period, item)
    return key if key in found else None


def _context_basis(context):
    """コンテキストIDから（連結・単体, 系統判定に使う基底）を返す。

    セグメント別（_...Member 接尾辞）は除く。ただし
    NonConsolidatedMember は単体の印として扱う。対象外の
    コンテキスト（前々期末など）は基底を None にする。
    """
    base, _, suffix = context.partition("_")
    if base not in _CONTEXT_FAMILY \
            and base not in _DIVIDEND_WINDOW_YEARS:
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
    # 配当の過去期行（窓だけのコンテキスト）は系統の判定に
    # 使わない（#523）。
    family_bases = [base for _, _, _, _, base, _ in candidates
                    if base in _CONTEXT_FAMILY]
    families = {_CONTEXT_FAMILY[base] for base in family_bases}
    current_families = {
        _CONTEXT_FAMILY[base]
        for base in family_bases
        if _CONTEXT_FAMILIES[_CONTEXT_FAMILY[base]][base] == "current"}
    if len(current_families) == 1:
        return current_families.pop()
    if len(families) <= 1:
        return families.pop() if families else None
    raise ValueError(
        "書類CSVに年度と中間期のコンテキストが混在しています")


def _parse_value(value, item):
    text = value.strip()
    if text in ("－", "-", ""):
        return None
    try:
        if item in ("basic_eps", "diluted_eps") \
                or item in DIVIDEND_ITEM_KEYS:
            # EPS・1株配当は円銭の小数（#472、#523）。JSONへ
            # そのまま保存できる float で保持する。
            return float(text.replace(",", ""))
        if item in ("issued_shares", "treasury_shares"):
            # 小数表記の書類がある（4896500.00、REITの口数
            # 2544.81。#523修正）。整数値なら従来どおり int、
            # 端数がある場合だけ float で保持する。
            number = Decimal(text.replace(",", ""))
            if not number.is_finite():
                raise ValueError("書類CSVの値が数値ではありません")
            if number == number.to_integral_value():
                return int(number)
            return float(number)
        return int(text.replace(",", ""))
    except (ValueError, InvalidOperation) as e:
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
