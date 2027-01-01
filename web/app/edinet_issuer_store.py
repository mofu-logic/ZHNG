"""別書類種別（発行者提出・第三者提出）の蓄積の保存。

発行者提出分は Issue #978、第三者提出分（大量保有・公開
買付関係）は Issue #983。蓄積テーブルと取得経路は共用し、
対象銘柄の対応付けだけが種別ごとに違う。

解析用DBの3テーブル（蓄積対象の銘柄・書類ごとの状態・書類CSV
の全行）のスキーマ作成、対象銘柄の同期、取得対象の選定、
結果の保存、充足の集計を置く。取得（HTTP）は
edinet_issuer_jobs が担う。

対象銘柄の正は登録銘柄（stocks）で、夜間反映が
sync_issuer_targets で同期する。財務抽出済み銘柄の集合は
登録銘柄全体と一致しないため対象の判定に使わない。
対象から外れた銘柄の蓄積済み行は消さない。
"""

from app.edinet_documents import ensure_index_columns, normalize_stock_code
from app.tuning import TUNING

# 発行者提出の別書類種別13種（有価証券届出書030・訂正040・
# 発行登録書080・訂正090・追補100・四半期報告書140・訂正150・
# 臨時報告書180・訂正190・自己株券買付状況報告書220・訂正230・
# 内部統制報告書235・訂正236）。有報・半期・確認書は財務系列
# の経路が扱うため含めない。090はCSV・XBRLとも無く、状態だけ
# を記録する（2027-01-01実測）。
ISSUER_DOC_TYPES = (
    "030", "040", "080", "090", "100", "140", "150",
    "180", "190", "220", "230", "235", "236")

# 第三者提出の書類種別10種（公開買付届出書240・訂正250・
# 撤回260・報告書270・訂正280・意見表明報告書290・訂正300・
# 対質問回答報告書310・大量保有報告書／変更報告書350・
# 訂正360、Issue #983・#986）。
# 提出者は保有者・買付者側で、インデックスの銘柄コードは
# 提出者のもののため対応付けに使わない。対象会社のEDINET
# コードは種別ごとに置き場所が違う（2027-01-01に書類一覧
# APIの標本で確認）。350/360は発行会社（issuerEdinetCode）、
# 240/250/260/270/280/310は対象会社（subjectEdinetCode）、
# 290/300は提出者本人（subjectEdinetCode は買付者側を指す）。
# 280は対象会社コードが全件空のため、空の場合は親書類
# （270）の対象会社コードで引く（Issue #986）。
THIRD_PARTY_DOC_TYPES = (
    "240", "250", "260", "270", "280", "290", "300", "310",
    "350", "360")

# 蓄積対象の全種別（発行者提出13種＋第三者提出10種）。
ACCUMULATION_DOC_TYPES = ISSUER_DOC_TYPES + THIRD_PARTY_DOC_TYPES

# 抽出形式の版。行の持ち方・除外規則を変えたら上げ、既存の
# 蓄積済み書類を再取得して置き換える。有報の対応表の版
# （EXTRACTION_MAPPING_VERSION）とは独立に持つ。
ISSUER_MAPPING_VERSION = 1

_TABLES = ("edinet_issuer_document_targets",
           "edinet_issuer_documents",
           "edinet_issuer_document_rows")

_SCHEMA_STATEMENTS = (
    (
        "CREATE TABLE IF NOT EXISTS edinet_issuer_document_targets ("
        " stock_code text PRIMARY KEY,"
        " updated_at timestamptz NOT NULL DEFAULT now()"
        ")"
    ),
    (
        "CREATE TABLE IF NOT EXISTS edinet_issuer_documents ("
        " doc_id text PRIMARY KEY,"
        " stock_code text NOT NULL,"
        " doc_type_code text NOT NULL,"
        " parent_doc_id text,"
        " period_start date,"
        " period_end date,"
        " submit_datetime timestamptz,"
        " status text NOT NULL,"
        " reason text,"
        " row_count integer NOT NULL DEFAULT 0,"
        " mapping_version integer,"
        " attempts integer NOT NULL DEFAULT 0,"
        " last_attempt_at timestamptz,"
        " extracted_at timestamptz"
        ")"
    ),
    (
        "CREATE INDEX IF NOT EXISTS edinet_issuer_documents_stock_idx"
        " ON edinet_issuer_documents(stock_code, doc_type_code)"
    ),
    (
        "CREATE TABLE IF NOT EXISTS edinet_issuer_document_rows ("
        " doc_id text NOT NULL,"
        " row_no integer NOT NULL,"
        " csv_file_name text NOT NULL,"
        " element_id text NOT NULL,"
        " item_name text,"
        " context_id text,"
        " relative_year text,"
        " consolidated_individual text,"
        " period_instant text,"
        " unit_id text,"
        " unit text,"
        " value_text text,"
        " PRIMARY KEY (doc_id, row_no)"
        ")"
    ),
    (
        "CREATE INDEX IF NOT EXISTS"
        " edinet_issuer_document_rows_element_idx"
        " ON edinet_issuer_document_rows(element_id)"
    ),
)

_ROW_COLUMNS = (
    "doc_id", "row_no", "csv_file_name", "element_id", "item_name",
    "context_id", "relative_year", "consolidated_individual",
    "period_instant", "unit_id", "unit", "value_text")


def ensure_issuer_schema(conn):
    """解析用DBの蓄積テーブルを冪等に作成する。

    本体Alembicには入れない。既に揃っていれば何もしない
    （ポーリング中の参照でDDLのロックを取りに行かないため）。
    """
    existing = {
        row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public' AND table_name IN"
            " ('edinet_issuer_document_targets',"
            "  'edinet_issuer_documents',"
            "  'edinet_issuer_document_rows')").fetchall()
    }
    if len(existing) == len(_TABLES):
        return
    for statement in _SCHEMA_STATEMENTS:
        conn.execute(statement)


def sync_issuer_targets(conn, stock_codes):
    """蓄積対象の銘柄を登録銘柄の集合へ同期し、件数を返す。

    コードは正規化し、空・重複は除く。集合に無い銘柄は対象
    から外す（蓄積済み行は消さない）。コミットは呼び出し側。
    """
    ensure_issuer_schema(conn)
    codes = sorted({
        code for code in (
            normalize_stock_code(c) for c in stock_codes) if code})
    for code in codes:
        conn.execute(
            "INSERT INTO edinet_issuer_document_targets(stock_code)"
            " VALUES (%s)"
            " ON CONFLICT(stock_code) DO UPDATE SET updated_at = now()",
            (code,))
    conn.execute(
        "DELETE FROM edinet_issuer_document_targets"
        " WHERE stock_code <> ALL(%s)", (codes,))
    return len(codes)


# EDINETコードから銘柄コードへの対応。発行者本人の提出書類の
# 組（edinet_code／stock_code）から引き、複数ある場合は最新
# の提出の組を採る（仮コードやコード変更で複数になるため）。
# EDINETコードリストの新規取得はしない（既存方針）。
_MAPPING_CTE = (
    "WITH edinet_stock_mapping AS ("
    " SELECT DISTINCT ON (edinet_code) edinet_code, stock_code"
    " FROM edinet_documents"
    " WHERE edinet_code IS NOT NULL AND stock_code IS NOT NULL"
    " ORDER BY edinet_code, submit_datetime DESC NULLS LAST,"
    " doc_id DESC) ")

# 書類ごとの対象銘柄（target.stock_code）。発行者提出分は
# インデックスの銘柄コードそのもの、第三者提出分は種別ごと
# の対象会社のEDINETコードから引く（THIRD_PARTY_DOC_TYPES
# のコメント参照）。
_TARGET_JOIN = (
    " LEFT JOIN edinet_stock_mapping mi"
    "  ON mi.edinet_code = d.issuer_edinet_code"
    " LEFT JOIN edinet_stock_mapping ms"
    "  ON ms.edinet_code = d.subject_edinet_code"
    " LEFT JOIN edinet_stock_mapping mf"
    "  ON mf.edinet_code = d.edinet_code"
    " LEFT JOIN edinet_documents p ON p.doc_id = d.parent_doc_id"
    " LEFT JOIN edinet_stock_mapping mp"
    "  ON mp.edinet_code = p.subject_edinet_code"
    " CROSS JOIN LATERAL (SELECT CASE"
    "  WHEN d.doc_type_code IN ('350', '360') THEN mi.stock_code"
    "  WHEN d.doc_type_code IN ('290', '300')"
    "   THEN COALESCE(mf.stock_code, d.stock_code)"
    "  WHEN d.doc_type_code IN"
    "   ('240', '250', '260', '270', '280', '310')"
    "   THEN COALESCE(ms.stock_code, mp.stock_code)"
    "  ELSE d.stock_code END AS stock_code) target")

# 取得対象の条件。未着手、再試行間隔を過ぎた失敗、版の古い
# 蓄積済み、対応付け先の銘柄が変わった蓄積済み、CSVなし・
# 取下げと記録した後にインデックス側が取得可能へ変わった
# 書類を対象にする。取得できない書類（unavailable）は
# 再試行しない。
_PENDING_WHERE = (
    " target.stock_code IN"
    " (SELECT stock_code FROM edinet_issuer_document_targets)"
    " AND d.doc_type_code = ANY(%s)"
    " AND (s.doc_id IS NULL"
    "  OR (s.status = 'failed'"
    "      AND s.last_attempt_at <= now() - %s * interval '1 second')"
    "  OR (s.status = 'ok' AND s.mapping_version < %s)"
    "  OR (s.status = 'ok' AND s.stock_code <> target.stock_code)"
    "  OR (s.status IN ('no_csv', 'withdrawn') AND d.csv_flag"
    "      AND COALESCE(d.withdrawal_status, '0') IN ('', '0')"
    "      AND COALESCE(d.legal_status, '1') <> '0'))"
)


def _pending_params():
    return [list(ACCUMULATION_DOC_TYPES),
            TUNING.edinet_issuer_documents.failure_retry_seconds,
            ISSUER_MAPPING_VERSION]


# 過去分の埋め戻しが済んでいない書類の条件。対応付けに要る
# コード列が空の第三者提出分（290/300は提出者で引けるため
# 除く）。埋め戻しは提出日単位の書類一覧の再取得で行う。
_NOT_BACKFILLED_WHERE = (
    "((doc_type_code IN ('350', '360')"
    "  AND issuer_edinet_code IS NULL)"
    " OR (doc_type_code IN"
    "   ('240', '250', '260', '270', '280', '310')"
    "  AND subject_edinet_code IS NULL"
    "  AND NOT EXISTS (SELECT 1 FROM edinet_documents p"
    "   WHERE p.doc_id = edinet_documents.parent_doc_id"
    "   AND p.subject_edinet_code IS NOT NULL)))")


def not_backfilled(conn):
    """埋め戻しが済んでいない書類を種別ごとに数えて返す。

    充足の分母（登録銘柄へ対応付けできた書類）には入らない
    ため、別に数えて見える形にする。
    """
    ensure_index_columns(conn)
    return [dict(row) for row in conn.execute(
        "SELECT doc_type_code, count(*) AS documents"
        " FROM edinet_documents"
        f" WHERE {_NOT_BACKFILLED_WHERE}"
        " GROUP BY doc_type_code ORDER BY doc_type_code").fetchall()]


def backfill_days(conn):
    """埋め戻しに要る提出日（JST）を古い順に返す。

    再取得済みの日は除く。再取得してもコードが空の書類は
    API側で空か一覧に載っていないもので、繰り返し取得しても
    埋まらないため（未埋め件数としては数え続ける）。
    """
    ensure_index_columns(conn)
    return [row["day"] for row in conn.execute(
        "SELECT DISTINCT"
        " (submit_datetime AT TIME ZONE 'Asia/Tokyo')::date AS day"
        " FROM edinet_documents"
        f" WHERE {_NOT_BACKFILLED_WHERE}"
        " AND submit_datetime IS NOT NULL"
        " AND (submit_datetime AT TIME ZONE 'Asia/Tokyo')::date"
        "  NOT IN (SELECT day FROM edinet_document_list_backfill)"
        " ORDER BY day").fetchall()]


def select_pending_documents(conn, limit):
    """取得対象の書類を提出日時の古い順に返す。

    古い書類ほど閲覧期間切れに近いため、古い順に取得して
    失う前に蓄積する。
    """
    ensure_issuer_schema(conn)
    ensure_index_columns(conn)
    return [dict(row) for row in conn.execute(
        _MAPPING_CTE +
        "SELECT d.doc_id, target.stock_code AS stock_code,"
        " d.doc_type_code,"
        " d.parent_doc_id, d.period_start, d.period_end,"
        " d.submit_datetime, d.csv_flag, d.legal_status,"
        " d.withdrawal_status"
        " FROM edinet_documents d"
        + _TARGET_JOIN +
        " LEFT JOIN edinet_issuer_documents s ON s.doc_id = d.doc_id"
        f" WHERE{_PENDING_WHERE}"
        " ORDER BY d.submit_datetime ASC NULLS LAST, d.doc_id"
        " LIMIT %s",
        (*_pending_params(), limit)).fetchall()]


def pending_count(conn):
    """取得対象の残件数を返す。"""
    ensure_issuer_schema(conn)
    ensure_index_columns(conn)
    return conn.execute(
        _MAPPING_CTE +
        "SELECT count(*) AS n FROM edinet_documents d"
        + _TARGET_JOIN +
        " LEFT JOIN edinet_issuer_documents s ON s.doc_id = d.doc_id"
        f" WHERE{_PENDING_WHERE}",
        _pending_params()).fetchone()["n"]


def store_document_result(conn, doc, status, reason, rows, attempted):
    """書類1件の結果を保存する（行は置き換え、再実行で冪等）。

    attempted が真のときだけ試行回数と最終試行日時を進める
    （CSVなし・取下げは取得を試みていないため進めない）。
    コミットは呼び出し側。
    """
    conn.execute(
        "DELETE FROM edinet_issuer_document_rows WHERE doc_id = %s",
        (doc["doc_id"],))
    if rows:
        with conn.cursor() as cursor:
            cursor.executemany(
                f"INSERT INTO edinet_issuer_document_rows"
                f"({', '.join(_ROW_COLUMNS)})"
                f" VALUES ({', '.join(['%s'] * len(_ROW_COLUMNS))})",
                [tuple([doc["doc_id"]] + [row[column] for column in
                                           _ROW_COLUMNS[1:]])
                 for row in rows])
    conn.execute(
        "INSERT INTO edinet_issuer_documents"
        "(doc_id, stock_code, doc_type_code, parent_doc_id,"
        " period_start, period_end, submit_datetime, status, reason,"
        " row_count, mapping_version, attempts, last_attempt_at,"
        " extracted_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, CASE WHEN %s THEN now() END,"
        " CASE WHEN %s = 'ok' THEN now() END)"
        " ON CONFLICT(doc_id) DO UPDATE SET"
        " stock_code = EXCLUDED.stock_code,"
        " doc_type_code = EXCLUDED.doc_type_code,"
        " parent_doc_id = EXCLUDED.parent_doc_id,"
        " period_start = EXCLUDED.period_start,"
        " period_end = EXCLUDED.period_end,"
        " submit_datetime = EXCLUDED.submit_datetime,"
        " status = EXCLUDED.status,"
        " reason = EXCLUDED.reason,"
        " row_count = EXCLUDED.row_count,"
        " mapping_version = EXCLUDED.mapping_version,"
        " attempts = edinet_issuer_documents.attempts"
        " + EXCLUDED.attempts,"
        " last_attempt_at = COALESCE(EXCLUDED.last_attempt_at,"
        " edinet_issuer_documents.last_attempt_at),"
        " extracted_at = EXCLUDED.extracted_at",
        (doc["doc_id"], doc["stock_code"], doc["doc_type_code"],
         doc.get("parent_doc_id"), doc.get("period_start"),
         doc.get("period_end"), doc.get("submit_datetime"),
         status, reason, len(rows), ISSUER_MAPPING_VERSION,
         1 if attempted else 0, attempted, status))


def coverage(conn):
    """対象書類の充足を種別・状態ごとに集計して返す。

    未着手は not_started として数え、充足の分母から落とさない。
    """
    ensure_issuer_schema(conn)
    ensure_index_columns(conn)
    return [dict(row) for row in conn.execute(
        _MAPPING_CTE +
        "SELECT d.doc_type_code,"
        " COALESCE(s.status, 'not_started') AS status,"
        " count(*) AS documents,"
        " COALESCE(sum(s.row_count), 0) AS rows"
        " FROM edinet_documents d"
        + _TARGET_JOIN +
        " LEFT JOIN edinet_issuer_documents s ON s.doc_id = d.doc_id"
        " WHERE target.stock_code IN"
        " (SELECT stock_code FROM edinet_issuer_document_targets)"
        " AND d.doc_type_code = ANY(%s)"
        " GROUP BY d.doc_type_code, COALESCE(s.status, 'not_started')"
        " ORDER BY d.doc_type_code, status",
        (list(ACCUMULATION_DOC_TYPES),)).fetchall()]


def has_pending_financial_jobs(conn):
    """待機中の財務抽出ジョブがあるかどうか。

    蓄積の取得が財務抽出を長時間待たせないよう、ジョブが
    入ったら譲る判定に使う。
    """
    exists = conn.execute(
        "SELECT to_regclass('edinet_financial_jobs') AS name"
    ).fetchone()["name"]
    if exists is None:
        return False
    return conn.execute(
        "SELECT EXISTS(SELECT 1 FROM edinet_financial_jobs"
        " WHERE status = 'pending') AS pending"
    ).fetchone()["pending"]
