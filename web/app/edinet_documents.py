"""EDINET書類の解析・スキーマ・検索（解析用DBの読み書きの形）。

edinet_index.py から切り出した（Issue #441）。書類一覧APIの応答の
解析（純粋関数）、解析用DBのテーブル作成、蓄積済み書類の検索を持つ。
取得（HTTP）と常駐ループは edinet_index_fetch.py /
edinet_index_serve.py、入口は edinet_index.py。
"""

import os
from datetime import date, datetime

import psycopg
from psycopg.rows import dict_row

from app.timezones import JST


_COLUMNS = (
    "doc_id", "edinet_code", "sec_code", "stock_code", "doc_type_code",
    "period_start", "period_end", "submit_datetime", "filer_name",
    "doc_description", "parent_doc_id", "csv_flag", "xbrl_flag",
    "legal_status", "withdrawal_status",
    # 第三者提出分の対象銘柄への対応付けと書類の分類に要る列
    # （Issue #983）。過去分は対象種別を含む提出日の再取得で
    # 埋めるため、それ以外の過去分は空のままになる。
    "issuer_edinet_code", "subject_edinet_code", "form_code",
    "ordinance_code", "current_report_reason",
)

# 既存テーブルへ後から足す列（すべて text）。
_ADDED_COLUMNS = (
    "issuer_edinet_code", "subject_edinet_code", "form_code",
    "ordinance_code", "current_report_reason",
)

_INDEX_STATEMENTS = {
    "edinet_documents_stock_code_idx":
        "CREATE INDEX edinet_documents_stock_code_idx"
        " ON edinet_documents(stock_code)",
    "edinet_documents_issuer_edinet_code_idx":
        "CREATE INDEX edinet_documents_issuer_edinet_code_idx"
        " ON edinet_documents(issuer_edinet_code)",
    "edinet_documents_subject_edinet_code_idx":
        "CREATE INDEX edinet_documents_subject_edinet_code_idx"
        " ON edinet_documents(subject_edinet_code)",
    "edinet_documents_type_submit_idx":
        "CREATE INDEX edinet_documents_type_submit_idx"
        " ON edinet_documents(doc_type_code, submit_datetime)",
    # EDINETコードから銘柄コードへの対応（最新の提出の組）を
    # 引くための部分インデックス（Issue #983）。
    "edinet_documents_edinet_stock_idx":
        "CREATE INDEX edinet_documents_edinet_stock_idx"
        " ON edinet_documents(edinet_code, submit_datetime DESC)"
        " WHERE edinet_code IS NOT NULL AND stock_code IS NOT NULL",
}

_UPSERT_SQL = (
    f"INSERT INTO edinet_documents({', '.join(_COLUMNS)})"
    f" VALUES ({', '.join(['%s'] * len(_COLUMNS))})"
    " ON CONFLICT(doc_id) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS[1:])
)


def normalize_stock_code(sec_code):
    """secCode を銘柄コードへ正規化する。

    5桁で末尾が "0" なら先頭4桁（例: "99990"→"9999"、
    "130A0"→"130A"）、4桁はそのまま、それ以外の非空は大文字化
    して保持する。None／空は None。
    """
    if sec_code is None:
        return None
    code = str(sec_code).strip().upper()
    if not code:
        return None
    if len(code) == 5 and code.endswith("0"):
        return code[:4]
    return code


def _parse_date(value):
    if not value:
        return None
    return date.fromisoformat(str(value))


def _parse_datetime(value):
    if not value:
        return None
    return datetime.strptime(
        str(value), "%Y-%m-%d %H:%M").replace(tzinfo=JST)


def parse_documents_payload(payload):
    """書類一覧APIの応答を蓄積用dictのリストへ変換する。

    全書類種別を保持し、種別では落とさない。形式が不正な場合は
    理由付き ValueError。任意項目の欠落は None（フラグは False）。
    """
    if not isinstance(payload, dict):
        raise ValueError("EDINET APIの応答がオブジェクトではありません")
    metadata = payload.get("metadata") or {}
    if str(metadata.get("status")) != "200":
        raise ValueError(
            f"EDINET APIがステータス{metadata.get('status')}を"
            f"返しました: {metadata.get('message') or ''}".rstrip())
    results = payload.get("results")
    if not isinstance(results, list):
        raise ValueError("EDINET APIの応答に書類一覧（results）がありません")
    rows = []
    for item in results:
        if not isinstance(item, dict) or not item.get("docID"):
            raise ValueError("docIDのない書類が含まれています")
        rows.append({
            "doc_id": item["docID"],
            "edinet_code": item.get("edinetCode"),
            "sec_code": item.get("secCode"),
            "stock_code": normalize_stock_code(item.get("secCode")),
            "doc_type_code": item.get("docTypeCode"),
            "period_start": _parse_date(item.get("periodStart")),
            "period_end": _parse_date(item.get("periodEnd")),
            "submit_datetime": _parse_datetime(item.get("submitDateTime")),
            "filer_name": item.get("filerName"),
            "doc_description": item.get("docDescription"),
            "parent_doc_id": item.get("parentDocID"),
            "csv_flag": item.get("csvFlag") == "1",
            "xbrl_flag": item.get("xbrlFlag") == "1",
            "legal_status": item.get("legalStatus"),
            "withdrawal_status": item.get("withdrawalStatus"),
            "issuer_edinet_code": item.get("issuerEdinetCode"),
            "subject_edinet_code": item.get("subjectEdinetCode"),
            "form_code": item.get("formCode"),
            "ordinance_code": item.get("ordinanceCode"),
            "current_report_reason": item.get("currentReportReason"),
        })
    return rows


def ensure_index_columns(conn):
    """インデックスの追加列と索引を冪等に揃える（Issue #983）。

    既に揃っていれば情報スキーマの確認だけで何もしない
    （ポーリング中の参照でDDLのロックを取りに行かないため）。
    テーブル自体が無ければ ensure_schema で全体を作る。
    """
    columns = {
        row["column_name"] for row in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public'"
            " AND table_name = 'edinet_documents'").fetchall()
    }
    if not columns:
        ensure_schema(conn)
        return
    for column in _ADDED_COLUMNS:
        if column not in columns:
            conn.execute(
                f"ALTER TABLE edinet_documents ADD COLUMN {column} text")
    indexes = {
        row["indexname"] for row in conn.execute(
            "SELECT indexname FROM pg_indexes"
            " WHERE schemaname = 'public'"
            " AND tablename = 'edinet_documents'").fetchall()
    }
    for name, statement in _INDEX_STATEMENTS.items():
        if name not in indexes:
            conn.execute(statement)
    # 書類一覧を再取得済みの日。再取得しても発行会社・対象
    # 会社のコードが空の書類（API側で空、または一覧に載って
    # いない）で同じ日を繰り返し取得しないための記録
    # （Issue #983）。
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edinet_document_list_backfill ("
        " day date PRIMARY KEY,"
        " document_count integer NOT NULL DEFAULT 0,"
        " fetched_at timestamptz NOT NULL DEFAULT now()"
        ")")


def ensure_schema(conn):
    """解析用DBのテーブルを冪等に作成する（本体Alembicには入れない）。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edinet_documents ("
        " doc_id text PRIMARY KEY,"
        " edinet_code text,"
        " sec_code text,"
        " stock_code text,"
        " doc_type_code text,"
        " period_start date,"
        " period_end date,"
        " submit_datetime timestamptz,"
        " filer_name text,"
        " doc_description text,"
        " parent_doc_id text,"
        " csv_flag boolean NOT NULL DEFAULT false,"
        " xbrl_flag boolean NOT NULL DEFAULT false,"
        " legal_status text,"
        " withdrawal_status text,"
        " issuer_edinet_code text,"
        " subject_edinet_code text,"
        " form_code text,"
        " ordinance_code text,"
        " current_report_reason text"
        ")")
    ensure_index_columns(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edinet_index_progress ("
        " id integer PRIMARY KEY,"
        " last_fetched_date date,"
        " updated_at timestamptz"
        ")")
    # 財務系列のテーブルも同じ入口で作る（スキーマ作成の入口を
    # 1つに保つ）。循環importを避けるため遅延importする。
    from app.edinet_financials import ensure_financial_schema
    ensure_financial_schema(conn)
    # J-Quants蓄積のテーブルも同じ入口で作る（Issue #487）。
    from app.jquants_fins import ensure_jquants_schema
    ensure_jquants_schema(conn)
    # 発行者提出の別書類種別の蓄積テーブルも同じ入口で作る
    # （Issue #978）。
    from app.edinet_issuer_store import ensure_issuer_schema
    ensure_issuer_schema(conn)


def search_edinet_documents(conn, stock_code, doc_type_codes=None):
    """銘柄コードで書類を検索する（提出日時の降順）。

    stock_code は正規化して照合するため、小文字・5桁末尾0の形でも
    引ける。doc_type_codes 指定時はその種別だけに絞る。
    """
    sql = (
        f"SELECT {', '.join(_COLUMNS)} FROM edinet_documents"
        " WHERE stock_code = %s")
    params = [normalize_stock_code(stock_code)]
    if doc_type_codes is not None:
        sql += " AND doc_type_code = ANY(%s)"
        params.append(list(doc_type_codes))
    sql += " ORDER BY submit_datetime DESC NULLS LAST, doc_id"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _unavailable(reason):
    return {"status": "unavailable", "reason": reason, "documents": []}


def search_edinet_documents_from_env(stock_code, doc_type_codes=None):
    """web側の読み取り経路。未設定・接続不可でも例外を投げない。"""
    url = os.environ.get("ANALYSIS_DATABASE_URL")
    if not url:
        return _unavailable(
            "ANALYSIS_DATABASE_URL が未設定のため"
            "EDINETインデックスを検索できません")
    try:
        with psycopg.connect(
                url, row_factory=dict_row, connect_timeout=5) as conn:
            documents = search_edinet_documents(
                conn, stock_code, doc_type_codes)
    except Exception:
        # 接続URL・パスワードを含む例外文字列は出さない。
        return _unavailable(
            "解析用DBへ接続できないか、EDINETインデックスが"
            "未作成のため検索できません")
    return {"status": "ok", "documents": documents}
