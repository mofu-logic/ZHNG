"""蓄積書類（別書類種別23種）の索引・検索結果・本文の整形。

Issue #994。純粋関数だけを置き、読み取り（解析用DBへの接続）は
ai_edinet_documents が担う。整形側でも表示上限（直近書類は種別
ごと2件・全体30件、検索は10書類・各5行・抜粋300字、本文は
8000字・1行の値は4000字）を守る。
"""

import re
from datetime import date, datetime

from app.timezones import JST

__all__ = [
    "DOCUMENT_STATUS_LABELS", "DOCUMENT_TYPE_NAMES",
    "format_document", "format_document_body",
    "format_document_index", "format_search_results",
]

# 蓄積対象の別書類種別23種（発行者提出13種・第三者提出10種、
# 正は edinet_issuer_store の ISSUER_DOC_TYPES /
# THIRD_PARTY_DOC_TYPES）。訂正・撤回・追補は元の種別と区別する。
DOCUMENT_TYPE_NAMES = {
    "030": "有価証券届出書",
    "040": "訂正有価証券届出書",
    "080": "発行登録書",
    "090": "訂正発行登録書",
    "100": "発行登録追補書類",
    "140": "四半期報告書",
    "150": "訂正四半期報告書",
    "180": "臨時報告書",
    "190": "訂正臨時報告書",
    "220": "自己株券買付状況報告書",
    "230": "訂正自己株券買付状況報告書",
    "235": "内部統制報告書",
    "236": "訂正内部統制報告書",
    "240": "公開買付届出書",
    "250": "訂正公開買付届出書",
    "260": "公開買付撤回届出書",
    "270": "公開買付報告書",
    "280": "訂正公開買付報告書",
    "290": "意見表明報告書",
    "300": "訂正意見表明報告書",
    "310": "対質問回答報告書",
    "350": "大量保有報告書／変更報告書",
    "360": "訂正大量保有報告書／変更報告書",
}

DOCUMENT_STATUS_LABELS = {
    "ok": "蓄積済み",
    "failed": "蓄積失敗",
    "unavailable": "取得不可",
    "no_csv": "CSVなし（書類CSVなし）",
    "withdrawn": "取下げ等",
}

_STATUS_ORDER = ("ok", "failed", "unavailable", "no_csv", "withdrawn")
_RECENT_PER_TYPE = 2
_RECENT_TOTAL = 30
_SEARCH_DOCUMENTS = 10
_SEARCH_ROWS = 5
_EXCERPT_CHARS = 300
_BODY_CHARS = 8000
_VALUE_CHARS = 4000


def _type_name(code):
    return DOCUMENT_TYPE_NAMES.get(code) or f"書類種別{code}"


def _status_label(status):
    return DOCUMENT_STATUS_LABELS.get(status) or str(status or "不明")


def _submit_date(value):
    """提出日をJSTの日付で示す。取れない場合は None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(JST)
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    return text[:10] or None


def _date_text(value):
    result = _submit_date(value)
    return result.isoformat() if isinstance(result, date) else (
        result or "不明")


def _period_text(document):
    start = document.get("period_start")
    end = document.get("period_end")
    if start is None and end is None:
        return "不明"
    return f"{_date_text(start)}〜{_date_text(end)}"


def _text_or_unknown(value):
    text = str(value).strip() if value is not None else ""
    return text or "不明"


def _doc_line(document):
    code = document.get("doc_type_code")
    row_count = document.get("row_count")
    return (
        f"提出日: {_date_text(document.get('submit_datetime'))} / "
        f"種別: {_type_name(code)}（{code}） / "
        f"書類説明: {_text_or_unknown(document.get('doc_description'))} / "
        f"提出者: {_text_or_unknown(document.get('filer_name'))} / "
        f"対象期間: {_period_text(document)} / "
        f"書類ID: {document.get('doc_id')} / "
        f"状態: {_status_label(document.get('status'))} / "
        f"行数: {row_count if row_count is not None else 0}行")


def _sort_key(document):
    submit = document.get("submit_datetime")
    if isinstance(submit, datetime):
        stamp = submit.timestamp() if submit.tzinfo else (
            submit.replace(tzinfo=JST).timestamp())
    elif isinstance(submit, date):
        stamp = datetime(
            submit.year, submit.month, submit.day,
            tzinfo=JST).timestamp()
    else:
        stamp = float("-inf")
    return (stamp, str(document.get("doc_id") or ""))


def _sorted_documents(documents):
    return sorted(documents or [], key=_sort_key, reverse=True)


def _summary_line(summary):
    code = summary.get("doc_type_code")
    counts = summary.get("status_counts") or {}
    parts = [
        f"{_status_label(status)} {counts[status]}件"
        for status in _STATUS_ORDER if counts.get(status)]
    parts += [
        f"{_status_label(status)} {count}件"
        for status, count in counts.items()
        if status not in _STATUS_ORDER and count]
    latest = summary.get("latest_submit_date")
    latest_text = _date_text(latest) if latest is not None else "なし"
    return (
        f"- {_type_name(code)}（{code}）: "
        f"蓄積済み {summary.get('ok_count') or 0}件、"
        f"最新提出日: {latest_text}、"
        f"状態別: {'、'.join(parts) if parts else 'なし'}")


def _recent_documents(documents):
    selected = []
    per_type = {}
    for document in _sorted_documents(documents):
        code = document.get("doc_type_code")
        if per_type.get(code, 0) >= _RECENT_PER_TYPE:
            continue
        per_type[code] = per_type.get(code, 0) + 1
        selected.append(document)
        if len(selected) >= _RECENT_TOTAL:
            break
    return selected


def format_document_index(index):
    """蓄積書類索引の本文を整形する（見出しは文脈側が付ける）。"""
    lines = [
        f"対象銘柄（{index.get('stock_code')}）の蓄積書類"
        "（別書類種別23種）の索引です。本文は常時文脈に入れず、"
        "必要時にツールで引いてください。不足項目は、まず"
        "search_edinet_documents で蓄積書類を検索し"
        "（Web検索の前に）、"
        "必要なら get_edinet_document で該当書類の本文を"
        "取得してください。",
        "",
        "### 種別ごとの蓄積状況",
    ]
    summaries = sorted(
        index.get("summaries") or [],
        key=lambda s: str(s.get("doc_type_code") or ""))
    if summaries:
        lines += [_summary_line(summary) for summary in summaries]
    else:
        lines.append("- 蓄積状況はありません（不足として明示）。")
    lines += ["", "### 直近の書類"]
    recent = _recent_documents(index.get("documents"))
    if recent:
        lines += [f"- {_doc_line(document)}" for document in recent]
    else:
        lines.append("- 書類はありません（不足として明示）。")
    return "\n".join(lines)


def _excerpt(value, query):
    """値の抜粋を300字までとし、一致語が残る形にする。"""
    text = "" if value is None else str(value)
    if len(text) <= _EXCERPT_CHARS:
        return text
    match = None
    for term in str(query or "").split():
        found = re.search(re.escape(term), text, re.IGNORECASE)
        if found and (match is None or found.start() < match.start()):
            match = found
    if match is None:
        # 一致が項目名・要素ID側にある場合は、冒頭の定型部分
        # だけにならないよう値の中央付近を抜粋する。
        start = max(0, (len(text) - _EXCERPT_CHARS) // 2)
    else:
        room = max(0, _EXCERPT_CHARS - (match.end() - match.start()))
        start = max(0, min(match.start() - room // 2,
                           len(text) - _EXCERPT_CHARS))
    excerpt = text[start:start + _EXCERPT_CHARS]
    prefix = "…" if start > 0 else ""
    suffix = "…" if start + _EXCERPT_CHARS < len(text) else ""
    return f"{prefix}{excerpt}{suffix}（切り捨て）"


def _row_line(row, value_text):
    unit = row.get("unit") or row.get("unit_id") or "不明"
    return (
        f"項目名: {_text_or_unknown(row.get('item_name'))} / "
        f"要素ID: {_text_or_unknown(row.get('element_id'))} / "
        f"コンテキスト: {_text_or_unknown(row.get('context_id'))} / "
        f"単位: {unit} / 値: {value_text}")


def format_search_results(query, total_matches, total_documents,
                          documents):
    """検索結果を整形する（上限は整形側でも守る）。"""
    shown = _sorted_documents(documents)[:_SEARCH_DOCUMENTS]
    shown_rows = sum(
        min(len(document.get("matches") or []), _SEARCH_ROWS)
        for document in shown)
    lines = [
        f"検索語「{query}」の一致は合計{total_matches}行、"
        f"{total_documents}書類です。表示は提出日の新しい順に"
        f"最大{_SEARCH_DOCUMENTS}書類、各書類最大{_SEARCH_ROWS}行、"
        f"値の抜粋は{_EXCERPT_CHARS}字までです。"]
    if (total_documents > len(shown)
            or total_matches > shown_rows):
        lines.append(
            "表示上限を超えた一致は切り捨てて表示していません。"
            "検索語を絞るか種別を指定してください。")
    for document in shown:
        lines.append(f"- {_doc_line(document)}")
        for row in (document.get("matches") or [])[:_SEARCH_ROWS]:
            lines.append(
                "  - " + _row_line(
                    row, _excerpt(row.get("value_text"), query)))
    return "\n".join(lines)


def _body_value(value):
    text = "" if value is None else str(value)
    if len(text) > _VALUE_CHARS:
        return text[:_VALUE_CHARS] + f"…（{_VALUE_CHARS}字で切り捨て）"
    return text or "（値なし）"


def format_document_body(rows):
    """書類の行を本文として整形する（メタ情報を除く）。"""
    return "\n".join(
        f"- {_row_line(row, _body_value(row.get('value_text')))}"
        for row in rows or [])


def format_document(document, rows, offset=0):
    """メタ情報と、offset から最大8000字の本文を整形する。"""
    body = format_document_body(rows)
    chunk = body[offset:offset + _BODY_CHARS]
    next_offset = offset + len(chunk)
    lines = [f"- {_doc_line(document)}"]
    parent = document.get("parent_doc_id")
    if parent:
        lines.append(
            f"- 親書類ID: {parent}"
            "（訂正関係: この書類は親書類の訂正分です）")
    lines.append(
        f"--- 本文ここから（全体{len(body)}字、offset {offset}） ---")
    lines.append(chunk)
    lines.append("--- 本文ここまで ---")
    if next_offset < len(body):
        lines.append(f"次のoffset: {next_offset}")
    else:
        lines.append("次のoffset: なし")
    return "\n".join(lines)
