"""解析用DBの財務系列キャッシュと抽出依頼（Issue #432、#437）。

スキーマ作成（冪等）、ジョブ表への抽出依頼、キャッシュと
インデックスの対象書類の突き合わせを置く。抽出そのもの
（取得・組み立て・保存）は edinet_financial_jobs が担う。
"""

import psycopg

from app.edinet_financial_items import (
    EXTRACTION_MAPPING_VERSION,
    SUPPLIED_QUALITATIVE_ITEM_KEYS,
)
from app.edinet_financial_selection import (
    ANNUAL_DOC_TYPES,
    INTERIM_DOC_TYPES,
    select_target_documents,
    selected_entries,
)
from app.edinet_index import normalize_stock_code, search_edinet_documents

_JOB_COLUMNS = ("id", "stock_code", "status", "reason",
                "requested_at", "updated_at")


_SCHEMA_STATEMENTS = (
    (
        "CREATE TABLE IF NOT EXISTS edinet_financial_series ("
        " stock_code text NOT NULL,"
        " period_kind text NOT NULL,"
        " period_start date,"
        " period_end date NOT NULL,"
        " basis text,"
        " accounting_standard text,"
        " values jsonb NOT NULL,"
        " dividend_window jsonb,"
        " segment_sales jsonb,"
        " absent_items jsonb NOT NULL,"
        " source_doc_id text,"
        " source_doc_description text,"
        " source_submit_datetime timestamptz,"
        " extracted_at timestamptz NOT NULL DEFAULT now(),"
        " PRIMARY KEY (stock_code, period_kind, period_end)"
        ")"
    ),
    (
        "CREATE TABLE IF NOT EXISTS edinet_financial_extractions ("
        " stock_code text PRIMARY KEY,"
        " status text NOT NULL,"
        " reason text,"
        " source_doc_ids jsonb NOT NULL,"
        " mapping_version integer,"
        " extracted_at timestamptz NOT NULL DEFAULT now()"
        ")"
    ),
    (
        "CREATE TABLE IF NOT EXISTS edinet_qualitative_history ("
        " stock_code text NOT NULL,"
        " item_key text NOT NULL,"
        " source_doc_id text NOT NULL,"
        " source_doc_description text,"
        " source_submit_datetime timestamptz,"
        " period_start date,"
        " period_end date,"
        " text_value text,"
        " structured_value jsonb,"
        " extracted_at timestamptz NOT NULL DEFAULT now(),"
        " PRIMARY KEY (stock_code, item_key, source_doc_id)"
        ")"
    ),
    (
        "CREATE TABLE IF NOT EXISTS edinet_financial_jobs ("
        " id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
        " stock_code text NOT NULL,"
        " status text NOT NULL,"
        " reason text,"
        " requested_at timestamptz NOT NULL DEFAULT now(),"
        " updated_at timestamptz NOT NULL DEFAULT now()"
        ")"
    ),
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS"
        " edinet_financial_jobs_active_idx"
        " ON edinet_financial_jobs(stock_code)"
        " WHERE status IN ('pending', 'running')"
    ),
)


def ensure_financial_schema(conn):
    """解析用DBの財務系列テーブルを冪等に作成する。

    本体Alembicには入れない。既に揃っていれば何もしない
    （ポーリング中の参照でDDLのロックを取りに行かないため）。
    """
    existing = {
        row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public' AND table_name IN"
            " ('edinet_financial_series',"
            "  'edinet_financial_extractions',"
            "  'edinet_financial_jobs',"
            "  'edinet_qualitative_history')").fetchall()
    }
    columns = {
        (row["table_name"], row["column_name"])
        for row in conn.execute(
            "SELECT table_name, column_name"
            " FROM information_schema.columns"
            " WHERE table_schema = 'public'"
            "  AND (table_name, column_name) IN"
            "  (('edinet_financial_series', 'accounting_standard'),"
            "   ('edinet_financial_series', 'dividend_window'),"
            "   ('edinet_financial_series', 'segment_sales'),"
            "   ('edinet_financial_extractions',"
            "    'mapping_version'))").fetchall()
    }
    if len(existing) == 4 and len(columns) == 4:
        return
    for statement in _SCHEMA_STATEMENTS:
        conn.execute(statement)
    # 旧スキーマへ会計基準と対応表の版の列を足す（Issue #437）。
    # 旧行はNULLのまま残し、旧キャッシュの判別に使う。配当の
    # 5年窓の列（#523）とセグメント別売上高の列（#942）も
    # 同じく、旧行はNULLのまま残す。
    conn.execute(
        "ALTER TABLE edinet_financial_series"
        " ADD COLUMN IF NOT EXISTS accounting_standard text")
    conn.execute(
        "ALTER TABLE edinet_financial_series"
        " ADD COLUMN IF NOT EXISTS dividend_window jsonb")
    conn.execute(
        "ALTER TABLE edinet_financial_series"
        " ADD COLUMN IF NOT EXISTS segment_sales jsonb")
    conn.execute(
        "ALTER TABLE edinet_financial_extractions"
        " ADD COLUMN IF NOT EXISTS mapping_version integer")


def _latest_job(conn, stock_code):
    row = conn.execute(
        f"SELECT {', '.join(_JOB_COLUMNS)} FROM edinet_financial_jobs"
        " WHERE stock_code = %s ORDER BY id DESC LIMIT 1",
        (stock_code,)).fetchone()
    return dict(row) if row else None


def request_extraction(conn, stock_code):
    """ジョブ表へ抽出依頼を入れる。実行中ならそれを返し重複を作らない。"""
    code = normalize_stock_code(stock_code)
    ensure_financial_schema(conn)
    job = _latest_job(conn, code)
    if job is not None and job["status"] in ("pending", "running"):
        return job
    if job is not None:
        row = conn.execute(
            "UPDATE edinet_financial_jobs SET status = 'pending',"
            " reason = NULL, requested_at = now(), updated_at = now()"
            f" WHERE id = %s RETURNING {', '.join(_JOB_COLUMNS)}",
            (job["id"],)).fetchone()
        return dict(row)
    try:
        with conn.transaction():
            row = conn.execute(
                "INSERT INTO edinet_financial_jobs(stock_code, status)"
                " VALUES (%s, 'pending')"
                f" RETURNING {', '.join(_JOB_COLUMNS)}",
                (code,)).fetchone()
    except psycopg.errors.UniqueViolation:
        return _latest_job(conn, code)
    return dict(row)


def _target_documents(conn, code):
    exists = conn.execute(
        "SELECT to_regclass('edinet_documents') AS name"
    ).fetchone()["name"]
    if exists is None:
        return select_target_documents([])
    documents = search_edinet_documents(
        conn, code, list(ANNUAL_DOC_TYPES + INTERIM_DOC_TYPES))
    return select_target_documents(documents)


def _selected_doc_ids(selected):
    entries = selected_entries(selected)
    ids = []
    for entry in entries:
        ids.append(entry["document"]["doc_id"])
        ids += [d["doc_id"] for d in entry["fallback_documents"]]
    return sorted(ids)


def get_cached_series(conn, stock_code,
                      qualitative_item_keys=None):
    """キャッシュとインデックスの対象書類を突き合わせて返す。"""
    code = normalize_stock_code(stock_code)
    ensure_financial_schema(conn)
    selected = _target_documents(conn, code)
    target_ids = _selected_doc_ids(selected)
    extraction = conn.execute(
        "SELECT status, reason, source_doc_ids, mapping_version"
        " FROM edinet_financial_extractions WHERE stock_code = %s",
        (code,)).fetchone()
    rows = conn.execute(
        "SELECT period_kind, period_start, period_end, basis,"
        " accounting_standard, values, dividend_window,"
        " segment_sales, absent_items, source_doc_id,"
        " source_doc_description,"
        " source_submit_datetime FROM edinet_financial_series"
        " WHERE stock_code = %s ORDER BY period_end",
        (code,)).fetchall()
    annual = [_period_dict(row) for row in rows
              if row["period_kind"] == "annual"][-10:]
    interim_rows = [_period_dict(row) for row in rows
                    if row["period_kind"] == "interim"]
    job = _latest_job(conn, code)
    status, reason = _cache_status(
        extraction, target_ids, annual, interim_rows, job)
    # 定性情報の履歴は消さないが、供給は現在の選定書類かつ
    # 抽出に使った書類の行に限る。取り下げ等で選定から外れた
    # 書類の文面を「最新有報分」として出さないため（#541）。
    extracted_ids = extraction["source_doc_ids"] if extraction else []
    supplied_ids = sorted(set(target_ids) & set(extracted_ids))
    return {
        "status": status,
        "reason": reason,
        "stock_code": code,
        "annual": annual,
        "interim": interim_rows[-1] if interim_rows else None,
        "qualitative_history": _qualitative_history(
            conn, code, supplied_ids, qualitative_item_keys),
        "job": job,
    }


def _qualitative_history(conn, code, doc_ids,
                         qualitative_item_keys=None):
    """定性情報の履歴を対象期間の古い順に返す（#541）。

    同一期間は提出日時の古い順。履歴自体は財務系列の置き換え
    では消さず変化を後から読み取れる形で保持するが、返すのは
    doc_ids（現在の選定書類かつ抽出に使った書類）の行だけ。
    """
    item_keys = (SUPPLIED_QUALITATIVE_ITEM_KEYS
                 if qualitative_item_keys is None
                 else qualitative_item_keys)
    if not doc_ids or not item_keys:
        return []
    # 供給は指定された明示リストの項目だけに限る。既定は従来
    # 7項目で、AI相談経路だけ27項目を指定する（#943、#993）。
    rows = conn.execute(
        "SELECT item_key, period_start, period_end, text_value,"
        " structured_value, source_doc_id, source_doc_description,"
        " source_submit_datetime FROM edinet_qualitative_history"
        " WHERE stock_code = %s AND source_doc_id = ANY(%s)"
        " AND item_key = ANY(%s)"
        " ORDER BY period_end, source_submit_datetime, item_key",
        (code, doc_ids, list(item_keys))
    ).fetchall()
    return [{
        "item_key": row["item_key"],
        "text": row["text_value"],
        "structured": row["structured_value"],
        "shareholders": (
            row["structured_value"] or []
            if row["item_key"] == "major_shareholders" else []),
        "period_start": row["period_start"],
        "period_end": row["period_end"],
        "source": {
            "doc_id": row["source_doc_id"],
            "doc_description": row["source_doc_description"],
            "submit_datetime": row["source_submit_datetime"],
        },
    } for row in rows]


def _period_dict(row):
    period = {
        "period_start": row["period_start"],
        "period_end": row["period_end"],
        "basis": row["basis"],
        "accounting_standard": row["accounting_standard"],
        "values": row["values"],
        "absent_items": row["absent_items"],
        "source": {
            "doc_id": row["source_doc_id"],
            "doc_description": row["source_doc_description"],
            "submit_datetime": row["source_submit_datetime"],
        },
    }
    # 旧キャッシュ（列がNULL）はキー自体を持たせない。整形側が
    # 「窓が無い＝不足」と「行なし＝対象外」を区別するため（#523）。
    if row.get("dividend_window") is not None:
        period["dividend_window"] = row["dividend_window"]
    # セグメントも同じく、旧キャッシュ（NULL）はキーを持たせず
    # 「未抽出」と「開示なし（空）」を区別する（#942）。
    if row.get("segment_sales") is not None:
        period["segment_sales"] = row["segment_sales"]
    return period


def _cache_status(extraction, target_ids, annual, interim_rows, job):
    if extraction is not None and \
            sorted(extraction["source_doc_ids"]) == target_ids:
        if _is_legacy_cache(extraction, annual, interim_rows):
            return "stale", \
                "会計基準の対応範囲が変わったため再抽出が必要です"
        if _is_outdated_mapping(extraction):
            return "stale", \
                "財務項目の対応表が変わったため再抽出が必要です"
        return extraction["status"], extraction["reason"]
    if extraction is not None or annual or interim_rows:
        return "stale", "対象書類が更新されているため再抽出が必要です"
    if job is not None and job["status"] == "failed":
        return "failed", job["reason"]
    return "missing", None


def _is_legacy_cache(extraction, annual, interim_rows):
    """IFRS対応前（Issue #437）の確定キャッシュかどうか。

    status "ifrs" で確定した分と、accounting_standard がNULLの
    旧系列行（単体で確定した ok 分、中間期が通期範囲で保存された
    分を含む）は、対象書類が一致していても再抽出が必要。
    新しく抽出した系列は単体でも基準が入るため ok のままになる。
    """
    if extraction["status"] == "ifrs":
        return True
    periods = [*annual, *interim_rows]
    return any(p["accounting_standard"] is None for p in periods)


def _is_outdated_mapping(extraction):
    """対応表の版が古いキャッシュかどうか。

    版を持たない旧キャッシュは版1として扱う。版3（#472）・
    版4（#523）の新項目、版5（#523修正）の配当の単体行抽出等、
    版6（#541）の定性情報、版7（#585）の評価・換算差額等・
    自己株式数、版8（#942）のセグメント別売上高、版9（#941）の
    損益・貸借・キャッシュフローの内訳、版10（#943）の文章
    ブロック等の抽出は日本基準・IFRSの両方に及ぶため、
    版が古いものは基準によらず再抽出が必要。版11（#973）の
    明細表、版12（#976）のセグメント日本語名も同じく、
    基準によらず再抽出が必要。
    """
    version = extraction.get("mapping_version") or 1
    return version < EXTRACTION_MAPPING_VERSION
