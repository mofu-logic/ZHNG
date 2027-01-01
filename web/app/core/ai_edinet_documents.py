"""蓄積書類（別書類種別23種）をAI相談から辿る読み取り入口。

Issue #994（ADR 053 Decision 4の実装）。常時文脈へ全文を入れず、
相談文脈には索引だけを置き、本文は検索・取得ツールで必要時に
引く。対象銘柄の正は edinet_issuer_documents.stock_code で、
書類説明・提出者は edinet_documents から引く（第三者提出分は
インデックス側の銘柄コードが提出者のもののため使わない）。

解析用DBへは SELECT のみ・定数回のクエリで問い合わせる。
接続は既存の fetch_financial_series と同じ形（環境変数
ANALYSIS_DATABASE_URL、未設定時は unavailable で不足明示）とし、
例外文字列に接続情報を含めない。入口は例外を投げず
{"status", "stock_code", "text", "reason"} を返す。
"""

import os
import re
from functools import partial

import psycopg
from psycopg.rows import dict_row

from app.core.ai_edinet_document_format import (
    DOCUMENT_STATUS_LABELS as DOCUMENT_STATUS_LABELS,
    DOCUMENT_TYPE_NAMES as DOCUMENT_TYPE_NAMES,
    format_document,
    format_document_body,
    format_document_index,
    format_search_results,
)
from app.edinet_documents import normalize_stock_code

__all__ = [
    "DOCUMENT_STATUS_LABELS", "DOCUMENT_TYPE_NAMES",
    "fetch_document_index", "format_document",
    "format_document_index", "format_search_results",
    "get_accumulated_document", "search_accumulated_documents",
]

_CODE_RE = re.compile(r"^[0-9A-Z]{4}$")
_MISSING_NOTE = "この情報は不足として明示し、推測で補わないでください。"
_DOC_COLUMNS = (
    "d.doc_id, d.stock_code, d.doc_type_code, d.parent_doc_id,"
    " d.period_start, d.period_end, d.submit_datetime, d.status,"
    " d.reason, d.row_count, i.filer_name, i.doc_description")
_DOC_FROM = (
    " FROM edinet_issuer_documents d"
    " LEFT JOIN edinet_documents i ON i.doc_id = d.doc_id")


def _result(status, code, text, reason=None):
    return {"status": status, "stock_code": code,
            "text": text, "reason": reason}


def _validated_code(stock_code):
    """正規化した銘柄コードを返す。不正なら (None, 正規化結果)。"""
    if isinstance(stock_code, bool) or not isinstance(
            stock_code, (str, int)):
        return None, None
    code = normalize_stock_code(stock_code)
    if code is None or not _CODE_RE.match(code):
        return None, code
    return code, code


def _invalid(code, message):
    reason = message
    return _result("invalid", code, f"エラー: {reason}。{_MISSING_NOTE}",
                   reason)


def _unavailable(code, what, detail=None):
    reason = detail or (
        f"解析用DBへ接続できないため{what}を取得できません")
    return _result("unavailable", code,
                   f"{reason}。{_MISSING_NOTE}", reason)


def _connect(db, code, what):
    """接続ファクトリを決める。使えない場合は (None, 結果dict)。"""
    factory = db
    if factory is None:
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            return None, _unavailable(
                code, what,
                "ANALYSIS_DATABASE_URL が未設定のため"
                f"{what}を取得できません")
        factory = partial(psycopg.connect, url, row_factory=dict_row,
                          connect_timeout=5)
    try:
        return factory(), None
    except Exception as e:
        # 接続URL・パスワードを含む例外文字列は出さない。
        return None, _unavailable(
            code, what,
            f"解析用DBへ接続できないため{what}を取得できません"
            f"（{type(e).__name__}）")


def _run(db, code, what, work):
    """接続して work(conn) を実行し、失敗は unavailable にする。"""
    conn, failure = _connect(db, code, what)
    if failure is not None:
        return failure
    try:
        return work(conn)
    except Exception as e:
        # 蓄積テーブル自体が無い場合も、蓄積なしと区別して不足。
        return _unavailable(
            code, what,
            f"解析用DBから{what}を取得できませんでした"
            f"（{type(e).__name__}）")
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
        close = getattr(conn, "close", None)
        if close is not None:
            close()


def _summaries(rows):
    by_type = {}
    for row in rows:
        summary = by_type.setdefault(row["doc_type_code"], {
            "doc_type_code": row["doc_type_code"], "ok_count": 0,
            "latest_submit_date": None, "status_counts": {}})
        summary["status_counts"][row["status"]] = row["cnt"]
        if row["status"] == "ok":
            summary["ok_count"] = row["cnt"]
            latest = row["latest_submit"]
            if latest is not None:
                from app.timezones import JST
                summary["latest_submit_date"] = (
                    latest.astimezone(JST).date()
                    if getattr(latest, "tzinfo", None) is not None
                    else latest)
    return list(by_type.values())


def fetch_document_index(stock_code, *, db=None):
    """相談文脈へ置く蓄積書類索引を返す。例外は投げない。"""
    code, normalized = _validated_code(stock_code)
    if code is None:
        return _invalid(normalized,
                        "銘柄コードは英数字4文字で指定してください")

    def work(conn):
        summary_rows = conn.execute(
            "SELECT doc_type_code, status, count(*) AS cnt,"
            " max(submit_datetime) AS latest_submit"
            " FROM edinet_issuer_documents WHERE stock_code = %s"
            " GROUP BY doc_type_code, status", (code,)).fetchall()
        if not summary_rows:
            reason = "対象銘柄の蓄積書類はありません"
            return _result(
                "no_documents", code,
                f"{reason}。蓄積書類索引は不足として明示し、"
                "推測で補わないでください。", reason)
        documents = conn.execute(
            "SELECT doc_id, stock_code, doc_type_code,"
            " parent_doc_id, period_start, period_end,"
            " submit_datetime, status, reason, row_count,"
            " filer_name, doc_description FROM ("
            " SELECT " + _DOC_COLUMNS + ","
            " row_number() OVER (PARTITION BY d.doc_type_code"
            "  ORDER BY d.submit_datetime DESC NULLS LAST,"
            "  d.doc_id DESC) AS rn"
            + _DOC_FROM + " WHERE d.stock_code = %s) ranked"
            " WHERE rn <= 2"
            " ORDER BY submit_datetime DESC NULLS LAST, doc_id DESC"
            " LIMIT 30", (code,)).fetchall()
        text = format_document_index({
            "stock_code": code,
            "summaries": _summaries(summary_rows),
            "documents": documents})
        return _result("ok", code, text)

    return _run(db, code, "蓄積書類索引", work)


def _like_pattern(term):
    escaped = (term.replace("\\", "\\\\")
               .replace("%", "\\%").replace("_", "\\_"))
    return f"%{escaped}%"


def _search_where(code, terms, doc_type_code):
    clauses = ["d.stock_code = %s", "d.status = 'ok'"]
    params = [code]
    if doc_type_code is not None:
        clauses.append("d.doc_type_code = %s")
        params.append(doc_type_code)
    for term in terms:
        pattern = _like_pattern(term)
        clauses.append(
            "(r.item_name ILIKE %s ESCAPE '\\'"
            " OR r.element_id ILIKE %s ESCAPE '\\'"
            " OR r.value_text ILIKE %s ESCAPE '\\')")
        params += [pattern, pattern, pattern]
    return " AND ".join(clauses), params


def search_accumulated_documents(stock_code, query,
                                 doc_type_code=None, *, db=None):
    """蓄積済み書類の行を部分一致で検索する。例外は投げない。"""
    code, normalized = _validated_code(stock_code)
    if code is None:
        return _invalid(normalized,
                        "銘柄コードは英数字4文字で指定してください")
    if not isinstance(query, str) or not query.split():
        return _invalid(code, "検索語を指定してください")
    terms = query.split()
    if doc_type_code is not None:
        if not isinstance(doc_type_code, str):
            return _invalid(code, "書類種別コードが不正です")
        doc_type_code = doc_type_code.strip() or None
        if (doc_type_code is not None
                and doc_type_code not in DOCUMENT_TYPE_NAMES):
            return _invalid(
                code,
                "書類種別コードは蓄積対象の23種別から"
                "指定してください")
    where, params = _search_where(code, terms, doc_type_code)
    from_sql = (
        " FROM edinet_issuer_document_rows r"
        " JOIN edinet_issuer_documents d ON d.doc_id = r.doc_id"
        " LEFT JOIN edinet_documents i ON i.doc_id = d.doc_id"
        f" WHERE {where}")

    def work(conn):
        totals = conn.execute(
            "SELECT count(*) AS total_matches,"
            " count(DISTINCT r.doc_id) AS total_documents"
            + from_sql, params).fetchone()
        if not totals["total_matches"]:
            reason = "検索語に一致する蓄積書類の行はありませんでした"
            return _result(
                "no_matches", code,
                f"{reason}。一致なしとして不足を明示し、"
                "推測で補わないでください。", reason)
        rows = conn.execute(
            "WITH matched AS (SELECT " + _DOC_COLUMNS + ","
            " r.row_no, r.element_id, r.item_name, r.context_id,"
            " r.unit, r.unit_id, r.value_text,"
            " row_number() OVER (PARTITION BY d.doc_id"
            "  ORDER BY r.row_no) AS rn,"
            " dense_rank() OVER (ORDER BY"
            "  d.submit_datetime DESC NULLS LAST,"
            "  d.doc_id DESC) AS doc_rank"
            + from_sql + ")"
            " SELECT * FROM matched WHERE rn <= 5 AND doc_rank <= 10"
            " ORDER BY submit_datetime DESC NULLS LAST,"
            " doc_id DESC, row_no", params).fetchall()
        documents = []
        by_id = {}
        for row in rows:
            document = by_id.get(row["doc_id"])
            if document is None:
                document = {key: row[key] for key in (
                    "doc_id", "stock_code", "doc_type_code",
                    "parent_doc_id", "period_start", "period_end",
                    "submit_datetime", "status", "reason",
                    "row_count", "filer_name", "doc_description")}
                document["matches"] = []
                by_id[row["doc_id"]] = document
                documents.append(document)
            document["matches"].append({key: row[key] for key in (
                "row_no", "element_id", "item_name", "context_id",
                "unit", "unit_id", "value_text")})
        text = format_search_results(
            query, totals["total_matches"],
            totals["total_documents"], documents)
        return _result("ok", code, text)

    return _run(db, code, "蓄積書類の検索結果", work)


def _validated_offset(offset):
    if isinstance(offset, bool):
        return None
    if isinstance(offset, int):
        return offset if offset >= 0 else None
    if isinstance(offset, str) and re.fullmatch(
            r"\d+", offset.strip()):
        return int(offset.strip())
    return None


def get_accumulated_document(stock_code, doc_id, offset=0, *, db=None):
    """蓄積書類1件のメタ情報と本文を返す。例外は投げない。"""
    code, normalized = _validated_code(stock_code)
    if code is None:
        return _invalid(normalized,
                        "銘柄コードは英数字4文字で指定してください")
    if not isinstance(doc_id, str) or not doc_id.strip():
        return _invalid(code, "書類IDを指定してください")
    doc_id = doc_id.strip()
    offset_value = _validated_offset(offset)
    if offset_value is None:
        return _invalid(
            code, "offset は0以上の整数で指定してください"
            "（範囲外・不正なoffsetです）")

    def work(conn):
        document = conn.execute(
            "SELECT " + _DOC_COLUMNS + _DOC_FROM
            + " WHERE d.doc_id = %s AND d.stock_code = %s",
            (doc_id, code)).fetchone()
        if document is None:
            # 他銘柄・存在しないを区別しない。
            reason = "対象銘柄の蓄積書類として見つかりません"
            return _result(
                "not_found", code,
                f"{reason}（書類ID: {doc_id}）。{_MISSING_NOTE}",
                reason)
        if document["status"] != "ok":
            reason = document.get("reason") or "理由は記録されていません"
            text = (
                f"書類ID: {doc_id} は蓄積されていません。"
                f"状態: {DOCUMENT_STATUS_LABELS.get(document['status'], document['status'])}、"
                f"理由: {reason}。{_MISSING_NOTE}")
            return _result("not_stored", code, text, reason)
        rows = conn.execute(
            "SELECT row_no, element_id, item_name, context_id,"
            " unit, unit_id, left(value_text, 4001) AS value_text"
            " FROM edinet_issuer_document_rows WHERE doc_id = %s"
            " ORDER BY row_no", (doc_id,)).fetchall()
        total = len(format_document_body(rows))
        if offset_value >= total and not (
                total == 0 and offset_value == 0):
            return _invalid(
                code,
                f"offset {offset_value} は本文の範囲外です"
                f"（全体{total}字）")
        text = format_document(document, rows, offset=offset_value)
        return _result("ok", code, text)

    return _run(db, code, "蓄積書類", work)
