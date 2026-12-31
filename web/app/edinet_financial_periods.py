"""抽出結果から年度・中間期の期間系列を組み立てる（Issue #432、#437）。

訂正書類に無い項目は同じ会計基準の親書類で補い、当期を前期より
優先して最大10年分を古い順に並べる純粋関数のみを置く。期間の正は
インデックスの対象期間ではなく書類CSVのDEI行の実期間とし
（半期報告書のインデックス期間は通期範囲のため）、DEIが無い
書類ではインデックスの期間へフォールバックする。期間ごとに
会計基準（accounting_standard）を持たせる。
"""

from datetime import timedelta

from app.edinet_financial_items import (
    DIVIDEND_ITEM_KEYS,
    ITEM_KEYS,
    QUALITATIVE_ITEM_KEYS,
)


def _first_present_values(sources):
    """優先順の（行なし項目, 値dict）列から項目ごとに最初の行ありを取る。"""
    values = {}
    absent = []
    for item in ITEM_KEYS:
        for absent_items, source_values in sources:
            if item not in absent_items:
                values[item] = source_values[item]
                break
        else:
            values[item] = None
            absent.append(item)
    return values, absent


def _entry_documents(entry):
    """訂正書類→親書類の順の書類列。"""
    return [entry["document"], *entry["fallback_documents"]]


def _merged_values(entry, parsed, period):
    """訂正書類に無い項目を親書類で補いながら1期間分を組み立てる。

    補完元は採用した会計基準と同じ基準の書類に限る。基準が食い違う
    親書類の値を混ぜると、移行前の基準の値が採用基準の期間の値と
    して保存されてしまうため（Issue #437）。訂正書類にDEIが無く
    基準が unknown の場合は親書類の基準を使い、その親書類で補う
    （unknown の書類は全項目行なし）。
    """
    docs = _entry_documents(entry)
    absent_key = ("absent_items" if period == "current"
                  else "prior_absent_items")
    standard = next(
        (parsed[doc["doc_id"]]["accounting_standard"] for doc in docs
         if parsed[doc["doc_id"]]["accounting_standard"] != "unknown"),
        "unknown")
    same_standard = [
        doc for doc in docs
        if parsed[doc["doc_id"]]["accounting_standard"] == standard]
    values, absent = _first_present_values([
        (parsed[doc["doc_id"]][absent_key], parsed[doc["doc_id"]][period])
        for doc in same_standard])
    basis = next(
        (parsed[doc["doc_id"]]["basis"] for doc in same_standard
         if parsed[doc["doc_id"]]["basis"] is not None), None)
    return values, absent, basis, standard


def _dei_date(entry, parsed, key):
    """訂正書類→親書類の順にDEIの実期間を探す。無ければ None。"""
    return next(
        (parsed[doc["doc_id"]].get(key)
         for doc in _entry_documents(entry)
         if parsed[doc["doc_id"]].get(key) is not None), None)


def _period_dates(entry, parsed, period):
    doc = entry["document"]
    if period == "current":
        start = _dei_date(entry, parsed, "period_start") \
            or doc.get("period_start")
        end = _dei_date(entry, parsed, "period_end") or doc["period_end"]
        return start, end
    end = _dei_date(entry, parsed, "prior_period_end") or (
        doc["period_start"] - timedelta(days=1))
    start = _dei_date(entry, parsed, "prior_period_start") or (
        end - (doc["period_end"] - doc["period_start"]))
    return start, end


def _merged_dividend_window(entry, parsed, standard):
    """当期期間に、その有報の1株配当5年窓を持たせる（#523）。

    訂正書類に無い項目は同じ会計基準の親書類で補う（値の補完と
    同じ規則）。半期報告書の窓は空listのままになる。
    """
    windows = [
        parsed[doc["doc_id"]].get("dividend_window") or []
        for doc in _entry_documents(entry)
        if parsed[doc["doc_id"]]["accounting_standard"] == standard]
    merged = []
    for years_ago in (4, 3, 2, 1, 0):
        entry_window = {"years_ago": years_ago, "absent_items": []}
        for item in DIVIDEND_ITEM_KEYS:
            for window in windows:
                found = next(
                    (w for w in window
                     if w["years_ago"] == years_ago
                     and item not in w["absent_items"]), None)
                if found is not None:
                    entry_window[item] = found[item]
                    break
            else:
                entry_window[item] = None
                entry_window["absent_items"].append(item)
        merged.append(entry_window)
    if not any(windows):
        return []
    return merged


def build_qualitative_snapshots(entries, parsed):
    """有報entryごとに定性情報のスナップショットを組み立てる（#541）。

    訂正書類に無い項目は親書類で補って訂正書類のスナップ
    ショットとし、親書類自身の分も履歴として残す（期間の
    組み立てと同じ規則。定性情報は会計基準によらないため、
    基準による補完制限は掛けない）。行なし・空の項目も
    text が None の項目として残し、「最新有報に無かった」
    ことと「未抽出」を区別する。半期報告書は対象にしない。
    """
    snapshots = []
    for entry in entries:
        docs = _entry_documents(entry)
        start, end = _period_dates(entry, parsed, "current")
        for index, doc in enumerate(docs):
            snapshots.append({
                "period_start": start,
                "period_end": end,
                "source": {
                    "doc_id": doc["doc_id"],
                    "doc_description": doc.get("doc_description"),
                    "submit_datetime": doc.get("submit_datetime"),
                },
                "items": {
                    item: _merged_qualitative_item(
                        docs[index:], parsed, item)
                    for item in QUALITATIVE_ITEM_KEYS},
            })
    return snapshots


# 明細表の項目キー→（文面のキーまたは None, 構造化値のキー）
# （#973）。文面と構造化行を1項目として履歴に持つ。
_STRUCTURED_DETAIL_ITEMS = {
    "policy_shareholdings": (None, "policy_shareholdings"),
    "directors_remuneration": (
        "directors_remuneration_text", "directors_remuneration"),
    "audit_fees": (None, "audit_fees"),
    "major_customers": (
        "major_customers", "major_customers_structured"),
    "ghg_emissions": (None, "ghg_emissions"),
}


def _merged_qualitative_item(docs, parsed, item):
    """訂正書類→親書類の順に、行のある最初の書類の分を取る。"""
    for doc in docs:
        qualitative = parsed[doc["doc_id"]].get("qualitative") or {}
        absent_items = qualitative.get("absent_items")
        if absent_items is None:
            absent_items = QUALITATIVE_ITEM_KEYS
        if item in absent_items:
            continue
        if item == "major_shareholders":
            shareholders = qualitative.get("major_shareholders") or []
            # 構造化行がある場合、文面ブロックは同じ内容の重複で
            # 住所の列も含むため保存しない（住所は抽出・保存
            # しない、#541）。文面だけある場合に限って残す。
            text = (None if shareholders else
                    qualitative.get("major_shareholders_text"))
            return {"text": text, "shareholders": shareholders,
                    "structured": shareholders or None}
        if item == "employees":
            return {"text": qualitative.get("employees_text"),
                    "shareholders": [],
                    "structured": qualitative.get("employees")}
        if item == "shareholding_by_category":
            return {"text": qualitative.get(item),
                    "shareholders": [],
                    "structured": qualitative.get(
                        "shareholding_by_category_structured")}
        if item == "research_and_development_expenses":
            return {"text": None, "shareholders": [],
                    "structured": qualitative.get(item)}
        if item in _STRUCTURED_DETAIL_ITEMS:
            text_key, structured_key = \
                _STRUCTURED_DETAIL_ITEMS[item]
            return {
                "text": (qualitative.get(text_key)
                         if text_key else None),
                "shareholders": [],
                "structured": qualitative.get(structured_key)}
        return {"text": qualitative.get(item), "shareholders": [],
                "structured": None}
    return {"text": None, "shareholders": [], "structured": None}


def _merged_segment_sales(entry, parsed, standard, period):
    """セグメント別売上高を一覧全体を1単位として補う（#942）。

    訂正書類にセグメント行が無ければ同じ会計基準の親書類の分を
    使う（値の補完と同じ規則）。どの書類にも無ければ空
    （単一セグメント等の開示なし）として返す。
    """
    for doc in _entry_documents(entry):
        doc_parsed = parsed[doc["doc_id"]]
        if doc_parsed["accounting_standard"] != standard:
            continue
        segment = (doc_parsed.get("segment_sales") or {}).get(period)
        if segment and segment.get("segments"):
            return segment
    return {"total_external_sales": None, "segments": []}


def _build_period(entry, parsed, period):
    doc = entry["document"]
    values, absent, basis, standard = _merged_values(
        entry, parsed, period)
    start, end = _period_dates(entry, parsed, period)
    return {
        "period_start": start,
        "period_end": end,
        "basis": basis,
        "accounting_standard": standard,
        "values": values,
        "absent_items": absent,
        # 5年窓は当期期間だけに持たせる。前期期間に次の有報の窓を
        # 持たせると、窓の相対年度が期間とずれる（#523）。
        "dividend_window": (
            _merged_dividend_window(entry, parsed, standard)
            if period == "current" else []),
        "segment_sales": _merged_segment_sales(
            entry, parsed, standard, period),
        "source": {
            "doc_id": doc["doc_id"],
            "doc_description": doc.get("doc_description"),
            "submit_datetime": doc.get("submit_datetime"),
        },
    }


def _build_annual_periods(entries, parsed):
    """当期を前期より優先して最大10年分を古い順に組み立てる。

    同一期末に会計基準の異なる候補がある場合（移行期）は、
    最新年度の基準で組み替えられた前期列を優先する。移行前の
    基準の当期列を混ぜると、IFRS期間だけを表示する前提が崩れる
    ため（Issue #437）。
    """
    contributions = {}
    # 前期（新しい書類の前期を優先）を先に入れ、当期で上書きする。
    for entry in entries:
        if entry["document"].get("period_start") is None:
            continue
        period = _build_period(entry, parsed, "prior")
        contributions.setdefault(period["period_end"], []).append(period)
    currents = {}
    for entry in entries:
        period = _build_period(entry, parsed, "current")
        currents[period["period_end"]] = period
    preferred = None
    if currents:
        latest = currents[max(currents)]["accounting_standard"]
        if latest in ("japanese", "ifrs"):
            preferred = latest
    periods = []
    for period_end in sorted(set(contributions) | set(currents)):
        candidates = []
        if period_end in currents:
            candidates.append(currents[period_end])
        candidates += contributions.get(period_end, [])
        periods.append(_merge_periods(candidates, preferred))
    return periods[-10:]


def _merge_periods(candidates, preferred_standard=None):
    """優先順の候補から項目ごとに最初の行ありの値を取る。

    最新年度の基準に合う候補があればそれを先頭に寄せる（移行期に
    組み替えられた前期列を正とするため）。補完元は先頭候補と同じ
    会計基準の候補に限る。移行前の基準の当期列で欠けた項目を補う
    と、表示しないはずの値（営業利益を表示しない企業の行なし等）が
    採用基準の期間の値として出てしまうため（Issue #437）。
    """
    if preferred_standard is not None:
        candidates = sorted(
            candidates,
            key=lambda c: c["accounting_standard"] != preferred_standard)
    merged = dict(candidates[0])
    same_standard = [
        candidate for candidate in candidates
        if candidate["accounting_standard"]
        == merged["accounting_standard"]]
    merged["values"], merged["absent_items"] = _first_present_values([
        (candidate["absent_items"], candidate["values"])
        for candidate in same_standard])
    if merged["basis"] is None:
        merged["basis"] = next(
            (c["basis"] for c in same_standard if c["basis"]), None)
    # セグメントは当期を前期より優先する候補順（candidates の
    # 並び）のまま、一覧全体を1単位として最初の行ありを取る
    # （#942）。当期分が開示なしで前期列だけにある期間は、
    # 前期列の組み替え分で補う。
    if not (merged.get("segment_sales") or {}).get("segments"):
        for candidate in same_standard:
            segment = candidate.get("segment_sales") or {}
            if segment.get("segments"):
                merged["segment_sales"] = segment
                break
    return merged
