"""抽出対象の開示書類の選定（Issue #432）。

インデックスの書類dict列から、年度（有価証券報告書・訂正）と
中間期（半期報告書・訂正）の対象を選ぶ純粋関数のみを置く。

有報は最大10件を選ぶ（#523）。財務系列の年度表示は前期併用で
最大10年分のまま変わらないが、各有報の経営指標等の5年窓を
繋ぐ配当履歴が最大14年分になる。9件のままだと13年分に留まる
ため、再抽出時の取得が1書類増える代わりに14年分を取る。
"""

ANNUAL_DOC_TYPES = ("120", "130")
INTERIM_DOC_TYPES = ("160", "170")


def select_target_documents(documents):
    """インデックスの書類dict列から抽出対象を選ぶ純粋関数。

    同一期末では提出日時の新しい書類（訂正）を優先し、残りは
    fallback_documents に新しい順で並べる。訂正書類は一覧APIで
    対象期間が空のため、親書類から期間を引き継ぐ（実物確認済み）。
    親も期間も無い書類は除く。
    """
    by_id = {doc["doc_id"]: doc for doc in documents}
    annual = _select_groups(documents, ANNUAL_DOC_TYPES, by_id)[:10]
    interim_groups = _select_groups(documents, INTERIM_DOC_TYPES, by_id)
    latest_annual_end = (
        annual[0]["document"]["period_end"] if annual else None)
    interim = None
    for group in interim_groups:
        if latest_annual_end is None or \
                group["document"]["period_end"] > latest_annual_end:
            interim = group
            break
    return {"annual": annual, "interim": interim}


def _select_groups(documents, doc_types, by_id):
    groups = {}
    for doc in documents:
        if doc.get("doc_type_code") not in doc_types:
            continue
        if not doc.get("csv_flag"):
            continue
        if doc.get("withdrawal_status") not in (None, "", "0"):
            continue
        if doc.get("legal_status") == "0":
            continue
        doc = _with_inherited_period(doc, by_id)
        if doc.get("period_end") is None:
            continue
        groups.setdefault(doc["period_end"], []).append(doc)
    selected = []
    for period_end in sorted(groups, reverse=True):
        docs = sorted(
            groups[period_end],
            key=lambda d: (d.get("submit_datetime") is not None,
                           d.get("submit_datetime"), d["doc_id"]),
            reverse=True)
        selected.append({"document": docs[0],
                         "fallback_documents": docs[1:]})
    return selected


def _with_inherited_period(doc, by_id):
    if doc.get("period_end") is not None:
        return doc
    parent = by_id.get(doc.get("parent_doc_id"))
    seen = {doc["doc_id"]}
    while parent is not None and parent["doc_id"] not in seen:
        if parent.get("period_end") is not None:
            return {**doc,
                    "period_start": parent.get("period_start"),
                    "period_end": parent["period_end"]}
        seen.add(parent["doc_id"])
        parent = by_id.get(parent.get("parent_doc_id"))
    return doc


def selected_entries(selected):
    """選定結果を年度＋中間期のentry列にする（中間期は末尾）。"""
    entries = list(selected["annual"])
    if selected["interim"] is not None:
        entries.append(selected["interim"])
    return entries
