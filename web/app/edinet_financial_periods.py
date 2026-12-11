"""抽出結果から年度・中間期の期間系列を組み立てる（Issue #432）。

訂正書類に無い項目は親書類で補い、当期を前期より優先して
最大10年分を古い順に並べる純粋関数のみを置く。
"""

from datetime import timedelta

from app.edinet_financial_csv import ITEM_ELEMENTS


def _first_present_values(sources):
    """優先順の（行なし項目, 値dict）列から項目ごとに最初の行ありを取る。"""
    values = {}
    absent = []
    for item in ITEM_ELEMENTS:
        for absent_items, source_values in sources:
            if item not in absent_items:
                values[item] = source_values[item]
                break
        else:
            values[item] = None
            absent.append(item)
    return values, absent


def _merged_values(entry, parsed, period):
    """訂正書類に無い項目を親書類で補いながら1期間分を組み立てる。"""
    docs = [entry["document"], *entry["fallback_documents"]]
    absent_key = ("absent_items" if period == "current"
                  else "prior_absent_items")
    values, absent = _first_present_values([
        (parsed[doc["doc_id"]][absent_key], parsed[doc["doc_id"]][period])
        for doc in docs])
    basis = next(
        (parsed[doc["doc_id"]]["basis"] for doc in docs
         if parsed[doc["doc_id"]]["basis"] is not None), None)
    return values, absent, basis


def _build_period(entry, parsed, period):
    doc = entry["document"]
    values, absent, basis = _merged_values(entry, parsed, period)
    if period == "current":
        start, end = doc.get("period_start"), doc["period_end"]
    else:
        end = doc["period_start"] - timedelta(days=1)
        start = end - (doc["period_end"] - doc["period_start"])
    return {
        "period_start": start,
        "period_end": end,
        "basis": basis,
        "values": values,
        "absent_items": absent,
        "source": {
            "doc_id": doc["doc_id"],
            "doc_description": doc.get("doc_description"),
            "submit_datetime": doc.get("submit_datetime"),
        },
    }


def _build_annual_periods(entries, parsed):
    """当期を前期より優先して最大10年分を古い順に組み立てる。"""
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
    periods = []
    for period_end in sorted(set(contributions) | set(currents)):
        candidates = []
        if period_end in currents:
            candidates.append(currents[period_end])
        candidates += contributions.get(period_end, [])
        periods.append(_merge_periods(candidates))
    return periods[-10:]


def _merge_periods(candidates):
    """優先順の候補から項目ごとに最初の行ありの値を取る。"""
    merged = dict(candidates[0])
    merged["values"], merged["absent_items"] = _first_present_values([
        (candidate["absent_items"], candidate["values"])
        for candidate in candidates])
    if merged["basis"] is None:
        merged["basis"] = next(
            (c["basis"] for c in candidates if c["basis"]), None)
    return merged
