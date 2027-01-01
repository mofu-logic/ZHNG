"""EDINET書類CSVからのセグメント別外部顧客向け売上高の抽出（#942）。

純粋関数のみを置く。要素IDの対応表は edinet_financial_items が
正。セグメントの日本語名は書類CSV（type=5）に含まれないため
ここではメンバーキー（会社拡張接頭辞を除いたもの）と値だけを
保持し、名前はラベルファイルから引いて併せる
（edinet_segment_label、#976）。事業名が変わればメンバー
キーも変わるため、期間ごとの開示どおりに保持する。
"""

import re

from app.edinet_financial_items import SEGMENT_EXTERNAL_SALES_ELEMENTS

# 期間（当期・前期）→コンテキスト基底。系統（年度・中間期）ごと。
_PERIOD_BASES = {
    "annual": {"current": "CurrentYearDuration",
               "prior": "Prior1YearDuration"},
    "interim": {"current": "InterimDuration",
                "prior": "Prior1InterimDuration"},
}

# 小計メンバー。報告セグメント計と合計は、構成要素と二重に
# なるため保持しない（合計はメンバーなし行で保持する）。
_SUBTOTAL_MEMBERS = {
    "ReportableSegmentsMember",
    "TotalOfReportableSegmentsAndOthersMember",
}
_OTHER_MEMBER = (
    "OperatingSegmentsNotIncludedInReportableSegmentsAndOther"
    "RevenueGeneratingBusinessActivitiesMember")
_RECONCILING_MEMBER = "ReconcilingItemsMember"
_NON_CONSOLIDATED = "NonConsolidatedMember"

# 会社拡張接頭辞（jpcrp030000-asr_E99999-000 等）。提出者ごとに
# 変わるため、メンバーキーからは除いて事業の同一性だけを残す。
_EXTENSION_PREFIX = re.compile(r"^[a-z]+\d+-[a-z]+_E\d+-\d+")


def _empty_period():
    return {"total_external_sales": None, "segments": []}


def parse_segment_sales(rows, family, standard, basis):
    """セグメント別外部顧客向け売上高を当期・前期分返す（#942）。

    形は {"current": 期間分, "prior": 期間分} で、期間分は
    {"total_external_sales": int|None, "segments":
    [{"member_key", "kind", "external_sales"}]}。並びは書類の
    行順。kind は報告セグメント reportable／その他 other／
    調整額 reconciling。行があって値が「－」のセグメントは
    external_sales=None で残し、セグメント開示が無い期間は
    segments=[]・合計Noneにする。連結書類では単体
    （NonConsolidatedMember_ 接頭辞）の行を拾わず、単体書類
    ではその形を拾う。会計基準が日本基準・IFRS以外、または
    連結・単体が決まらない書類では空にする。同一メンバーで
    値の食い違う重複は既存の財務項目と同じく失敗させる。
    """
    elements = SEGMENT_EXTERNAL_SALES_ELEMENTS.get(standard)
    if elements is None or basis is None or family not in _PERIOD_BASES:
        return {"current": _empty_period(), "prior": _empty_period()}
    return {
        period: _period_segment_sales(rows, elements, base, basis)
        for period, base in _PERIOD_BASES[family].items()
    }


def _period_segment_sales(rows, elements, base, basis):
    """1期間分。候補要素は優先順に、セグメント行のあるものを選ぶ。

    IFRSの売上収益表示と売上高表示のように要素が分かれる場合、
    合計行だけの要素よりセグメント行のある要素を優先する。
    """
    candidates = [
        _element_segment_sales(rows, element, base, basis)
        for element in elements]
    for candidate in candidates:
        if candidate["segments"]:
            return candidate
    for candidate in candidates:
        if candidate["total_external_sales"] is not None:
            return candidate
    return _empty_period()


def _element_segment_sales(rows, element, base, basis):
    total = None
    total_seen = False
    segments = []
    seen = {}
    for row in rows:
        if row[0] != element or row[6] != "JPY":
            continue
        row_base, _, suffix = row[2].partition("_")
        if row_base != base:
            continue
        member = _member_of(suffix, basis)
        if member is None:
            continue
        value = _parse_value(row[8], element)
        if member == "":
            if total_seen and total != value:
                raise ValueError(
                    "書類CSVに値の食い違う重複行があります"
                    f"（{element}）")
            total_seen = True
            total = value
            continue
        if member in _SUBTOTAL_MEMBERS:
            continue
        key = _EXTENSION_PREFIX.sub("", member)
        if key in seen:
            if seen[key] != value:
                raise ValueError(
                    "書類CSVに値の食い違う重複行があります"
                    f"（{element}）")
            continue
        seen[key] = value
        segments.append({
            "member_key": key,
            "kind": _kind_of(key),
            "external_sales": value,
        })
    return {"total_external_sales": total, "segments": segments}


def _member_of(suffix, basis):
    """コンテキスト接尾辞からメンバー名を返す。

    合計行は空文字、対象外（連結・単体の別が合わない行）は
    None。単体のセグメント行は NonConsolidatedMember_ 接頭辞を
    除いた残りがメンバー名になる。
    """
    if basis == "consolidated":
        if suffix == "":
            return ""
        if suffix == _NON_CONSOLIDATED or suffix.startswith(
                _NON_CONSOLIDATED + "_"):
            return None
        return suffix
    # 単体書類。合計は NonConsolidatedMember のみ、セグメントは
    # その接頭辞付きの行だけが実在する（実物確認済み、#942）。
    if suffix == _NON_CONSOLIDATED:
        return ""
    if suffix.startswith(_NON_CONSOLIDATED + "_"):
        return suffix[len(_NON_CONSOLIDATED) + 1:]
    return None


def _kind_of(member_key):
    if member_key == _OTHER_MEMBER:
        return "other"
    if member_key == _RECONCILING_MEMBER:
        return "reconciling"
    return "reportable"


def _parse_value(value, element):
    text = value.strip()
    if text in ("－", "-", ""):
        return None
    try:
        return int(text.replace(",", ""))
    except ValueError as e:
        raise ValueError(
            f"書類CSVの値が数値ではありません（{element}）") from e
