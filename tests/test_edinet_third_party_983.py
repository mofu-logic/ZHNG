"""Issue #983: EDINET蓄積の段階3（第三者提出の書類種別）。

公開買付関係240/250/260/270/280/290/300と大量保有関係
350/360を、登録銘柄分について書類単位で蓄積する。対象銘柄の
対応付けは種別ごとに決める（350/360は発行会社、240/250/
260/270/280は対象会社、290/300は提出者本人）。インデックスの
銘柄コード（提出者のもの）は対応付けに使わない。過去分は
書類一覧の再取得で発行会社・対象会社のEDINETコードを埋める。

コードの付き方は2027-01-01に書類一覧APIの標本で実物確認した
形に沿う（値は見ていない）。
"""
import asyncio
import csv
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from test_edinet_financials_432 import (
    TEST_KEY,
    _FakeDocumentHttp,
    _FakeResponse,
    _db_factory,
    _seed_document,
    analysis_db,  # noqa: F401  (fixture)
)

HEADER = ["要素ID", "項目名", "コンテキストID", "相対年度",
          "連結・個別", "期間・時点", "ユニットID", "単位", "値"]


def _zip_bytes(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t",
                        lineterminator="\r\n")
    writer.writerow(HEADER)
    writer.writerows(rows)
    content = buffer.getvalue().encode("utf-16")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("main.csv", content)
    return out.getvalue()


def _row(element, value):
    return [element, "項目", "FilingDateInstant", "当期", "その他",
            "時点", "－", "－", value]


@pytest.fixture()
def issuer_db(analysis_db):  # noqa: F811
    from app.edinet_documents import ensure_index_columns
    from app.edinet_issuer_store import ensure_issuer_schema
    ensure_issuer_schema(analysis_db)
    ensure_index_columns(analysis_db)
    tables = ("edinet_issuer_document_rows",
              "edinet_issuer_documents",
              "edinet_issuer_document_targets",
              "edinet_document_list_backfill")
    for table in tables:
        analysis_db.execute(f"TRUNCATE {table} CASCADE")
    analysis_db.commit()
    yield analysis_db
    for table in tables:
        analysis_db.execute(f"TRUNCATE {table} CASCADE")
    analysis_db.commit()


class _Env:
    def __init__(self):
        self.http = _FakeDocumentHttp()
        self.events = []
        self.sleeps = []

    async def sleep(self, seconds):
        self.sleeps.append(seconds)

    def emit(self, event, severity="INFO", **attrs):
        self.events.append({"event": event, "severity": severity,
                            "attributes": dict(attrs)})


def _process(env, **kwargs):
    from app.edinet_issuer_jobs import process_issuer_documents
    kwargs.setdefault("db", _db_factory)
    kwargs.setdefault("api_key", TEST_KEY)
    kwargs.setdefault("interval_seconds", 0)
    kwargs.setdefault("sleep", env.sleep)
    kwargs.setdefault("httpx_module", env.http.namespace())
    kwargs.setdefault("emit_event", env.emit)
    return asyncio.run(process_issuer_documents(**kwargs))


def _seed_targets(conn, codes):
    from app.edinet_issuer_store import sync_issuer_targets
    sync_issuer_targets(conn, codes)
    conn.commit()


def _doc(conn, doc_id, doc_type, **overrides):
    overrides.setdefault("doc_type_code", doc_type)
    overrides.setdefault(
        "submit_datetime", datetime(2026, 6, 25, 15, 0))
    return _seed_document(conn, doc_id=doc_id, **overrides)


def _issuer_doc(conn, doc_id="S100ISSUER", edinet="E99999",
                stock="9999", **overrides):
    """発行者本人の提出書類（EDINETコードと銘柄コードの組）。"""
    return _doc(conn, doc_id, "120", edinet_code=edinet,
                sec_code=f"{stock}0", stock_code=stock, **overrides)


def _stored(conn, doc_id):
    return conn.execute(
        "SELECT * FROM edinet_issuer_documents WHERE doc_id = %s",
        (doc_id,)).fetchone()


def _ok_response():
    return _FakeResponse(content=_zip_bytes([
        _row("jplvh_cor:NameOfIssuer", "架空商事")]))


# ------------------------------------------------- 純粋関数: 書類一覧の解析

def test_parse_documents_payload_keeps_classification_fields():
    from app.edinet_documents import parse_documents_payload
    rows = parse_documents_payload({
        "metadata": {"status": "200"},
        "results": [{
            "docID": "S100TEST1", "edinetCode": "E11111",
            "secCode": None, "docTypeCode": "350",
            "issuerEdinetCode": "E99999",
            "subjectEdinetCode": None,
            "formCode": "030000", "ordinanceCode": "060",
            "currentReportReason": None,
            "submitDateTime": "2026-06-25 15:00",
            "csvFlag": "1", "xbrlFlag": "1",
        }, {
            "docID": "S100TEST2", "edinetCode": "E99999",
            "secCode": "99990", "docTypeCode": "180",
            "currentReportReason": "テスト理由",
            "submitDateTime": "2026-06-25 15:00",
            "csvFlag": "1", "xbrlFlag": "1",
        }],
    })
    assert rows[0]["issuer_edinet_code"] == "E99999"
    assert rows[0]["subject_edinet_code"] is None
    assert rows[0]["form_code"] == "030000"
    assert rows[0]["ordinance_code"] == "060"
    assert rows[0]["current_report_reason"] is None
    assert rows[1]["current_report_reason"] == "テスト理由"
    assert rows[1]["issuer_edinet_code"] is None


def test_third_party_doc_types():
    from app.edinet_issuer_store import (
        ISSUER_DOC_TYPES, THIRD_PARTY_DOC_TYPES)
    assert THIRD_PARTY_DOC_TYPES == (
        "240", "250", "260", "270", "280", "290", "300", "310",
        "350", "360")
    assert not set(ISSUER_DOC_TYPES) & set(THIRD_PARTY_DOC_TYPES)


def test_ensure_schema_adds_columns_to_existing_table(issuer_db):
    from app import edinet_index
    for column in ("issuer_edinet_code", "subject_edinet_code",
                   "form_code", "ordinance_code",
                   "current_report_reason"):
        issuer_db.execute(
            f"ALTER TABLE edinet_documents DROP COLUMN {column}")
    issuer_db.commit()
    edinet_index.ensure_schema(issuer_db)
    issuer_db.commit()
    columns = {row["column_name"] for row in issuer_db.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public'"
        " AND table_name = 'edinet_documents'").fetchall()}
    assert {"issuer_edinet_code", "subject_edinet_code",
            "form_code", "ordinance_code",
            "current_report_reason"} <= columns


# ------------------------------------------------- 対応付けと蓄積

def test_process_accumulates_by_target_company(issuer_db):
    """350は発行会社、240は対象会社、290は提出者本人で引く。"""
    _seed_targets(issuer_db, ["9999", "8888"])
    _issuer_doc(issuer_db)
    _issuer_doc(issuer_db, "S100ISSUER2", edinet="E88888",
                stock="8888")
    # 350: 提出者は非上場の保有者、発行会社が登録銘柄9999
    _doc(issuer_db, "S100LVH001", "350", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code="E99999", subject_edinet_code=None)
    # 240: 買付者は登録銘柄8888、対象会社が登録銘柄9999
    _doc(issuer_db, "S100TOB001", "240", edinet_code="E88888",
         sec_code="88880", stock_code="8888",
         issuer_edinet_code=None, subject_edinet_code="E99999",
         submit_datetime=datetime(2026, 6, 26, 15, 0))
    # 290: 提出者（対象会社）が9999、subjectは買付者8888
    _doc(issuer_db, "S100OPN001", "290", edinet_code="E99999",
         sec_code="99990", stock_code="9999",
         issuer_edinet_code=None, subject_edinet_code="E88888",
         parent_doc_id="S100TOB001",
         submit_datetime=datetime(2026, 6, 27, 15, 0))
    env = _Env()
    for doc_id in ("S100LVH001", "S100TOB001", "S100OPN001"):
        env.http.responses[doc_id] = _ok_response()
    summary = _process(env)
    assert summary["status"] == "ok"
    assert summary["succeeded"] == 3
    assert summary["remaining"] == 0
    for doc_id in ("S100LVH001", "S100TOB001", "S100OPN001"):
        stored = _stored(issuer_db, doc_id)
        assert stored["status"] == "ok"
        # 状態の銘柄コードは対応付けした対象銘柄（提出者ではない）
        assert stored["stock_code"] == "9999"
    assert _stored(issuer_db, "S100OPN001")["parent_doc_id"] == \
        "S100TOB001"


def test_process_skips_when_target_not_registered(issuer_db):
    """提出者が登録銘柄でも対象が未登録なら蓄積しない。"""
    _seed_targets(issuer_db, ["8888"])
    _issuer_doc(issuer_db)
    _issuer_doc(issuer_db, "S100ISSUER2", edinet="E88888",
                stock="8888")
    _doc(issuer_db, "S100LVH001", "350", edinet_code="E88888",
         sec_code="88880", stock_code="8888",
         issuer_edinet_code="E99999", subject_edinet_code=None)
    env = _Env()
    env.http.responses["S100LVH001"] = _ok_response()
    summary = _process(env)
    assert summary["processed"] == 0
    assert summary["remaining"] == 0
    assert _stored(issuer_db, "S100LVH001") is None
    assert env.http.requests == []


def test_mapping_uses_latest_stock_code_pair(issuer_db):
    """EDINETコードに複数の銘柄コードがある場合は最新の組。"""
    _seed_targets(issuer_db, ["9999"])
    _issuer_doc(issuer_db, "S100OLD001", stock="0000",
                submit_datetime=datetime(2022, 6, 17, 15, 0))
    _issuer_doc(issuer_db, "S100NEW001", stock="9999",
                submit_datetime=datetime(2026, 6, 20, 15, 0))
    _doc(issuer_db, "S100LVH001", "360", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code="E99999", subject_edinet_code=None,
         parent_doc_id="S100LVH000")
    env = _Env()
    env.http.responses["S100LVH001"] = _ok_response()
    summary = _process(env)
    assert summary["succeeded"] == 1
    stored = _stored(issuer_db, "S100LVH001")
    assert stored["stock_code"] == "9999"
    assert stored["parent_doc_id"] == "S100LVH000"


def test_coverage_includes_third_party_and_not_backfilled(issuer_db):
    from app.edinet_issuer_store import coverage, not_backfilled
    _seed_targets(issuer_db, ["9999"])
    _issuer_doc(issuer_db)
    _doc(issuer_db, "S100LVH001", "350", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code="E99999", subject_edinet_code=None)
    # 過去分が未埋めの書類（発行会社コードなし）
    _doc(issuer_db, "S100LVH002", "350", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code=None,
         submit_datetime=datetime(2026, 6, 24, 15, 0))
    result = {(r["doc_type_code"], r["status"]): r["documents"]
              for r in coverage(issuer_db)}
    # 未埋め分は分母に入らず、別に数える
    assert result == {("350", "not_started"): 1}
    assert not_backfilled(issuer_db) == [
        {"doc_type_code": "350", "documents": 1}]


# ------------------------------------------------- 過去分の埋め戻し

def _documents_payload(items):
    return _FakeResponse(
        content=json.dumps({
            "metadata": {"status": "200"}, "results": items,
        }).encode(),
        content_type="application/json")


def test_process_backfills_index_then_accumulates(issuer_db):
    """未埋めの過去分は書類一覧の再取得で埋めてから蓄積する。"""
    _seed_targets(issuer_db, ["9999"])
    _issuer_doc(issuer_db)
    _doc(issuer_db, "S100LVH001", "350", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code=None,
         submit_datetime=datetime(
             2026, 6, 25, 15, 0,
             tzinfo=timezone(timedelta(hours=9))))
    env = _Env()
    env.http.responses["documents.json"] = _documents_payload([{
        "docID": "S100LVH001", "edinetCode": "E11111",
        "secCode": None, "docTypeCode": "350",
        "issuerEdinetCode": "E99999", "subjectEdinetCode": None,
        "formCode": "030000", "ordinanceCode": "060",
        "submitDateTime": "2026-06-25 15:00",
        "filerName": "架空保有者", "csvFlag": "1", "xbrlFlag": "1",
        "legalStatus": "1", "withdrawalStatus": "0",
    }])
    env.http.responses["S100LVH001"] = _ok_response()
    summary = _process(env)
    assert summary["status"] == "ok"
    assert summary["backfilled_days"] == 1
    assert summary["succeeded"] == 1
    assert summary["not_backfilled"] == 0
    index_row = issuer_db.execute(
        "SELECT issuer_edinet_code, form_code FROM edinet_documents"
        " WHERE doc_id = 'S100LVH001'").fetchone()
    assert index_row["issuer_edinet_code"] == "E99999"
    assert index_row["form_code"] == "030000"
    assert _stored(issuer_db, "S100LVH001")["stock_code"] == "9999"
    # 書類一覧の取得は日付指定で、進捗（日次差分の起点）は動かさない
    list_requests = [r for r in env.http.requests
                     if r["doc_id"] == "documents.json"]
    assert list_requests[0]["params"]["date"] == "2026-06-25"
    assert issuer_db.execute(
        "SELECT count(*) AS n FROM edinet_index_progress"
    ).fetchone()["n"] == 0


def test_process_backfill_failure_still_accumulates_mapped(issuer_db):
    """埋め戻しの失敗は記録し、対応付け済み分の蓄積は進める。"""
    _seed_targets(issuer_db, ["9999"])
    _issuer_doc(issuer_db)
    _doc(issuer_db, "S100LVH001", "350", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code="E99999", subject_edinet_code=None)
    _doc(issuer_db, "S100LVH002", "350", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code=None,
         submit_datetime=datetime(2026, 6, 24, 15, 0))
    env = _Env()
    env.http.responses["documents.json"] = _FakeResponse(
        status_code=500, content=b"error",
        content_type="application/json")
    env.http.responses["S100LVH001"] = _ok_response()
    summary = _process(env)
    assert summary["status"] == "failed"
    assert summary["backfilled_days"] == 0
    assert summary["not_backfilled"] == 1
    assert summary["succeeded"] == 1
    assert TEST_KEY not in str(summary)
    assert TEST_KEY not in str(env.events)


def test_process_backfill_does_not_refetch_attempted_day(issuer_db):
    """再取得してもコードが空の書類は、同じ日を繰り返し取らない。"""
    _seed_targets(issuer_db, ["9999"])
    _doc(issuer_db, "S100LVH001", "350", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code=None,
         submit_datetime=datetime(
             2026, 6, 25, 15, 0,
             tzinfo=timezone(timedelta(hours=9))))
    env = _Env()
    # 書類一覧に載っていない（またはコードが空の）書類
    env.http.responses["documents.json"] = _documents_payload([])
    summary = _process(env)
    assert summary["backfilled_days"] == 1
    assert summary["not_backfilled"] == 1
    env2 = _Env()
    env2.http.responses["documents.json"] = _documents_payload([])
    summary2 = _process(env2)
    assert summary2["backfilled_days"] == 0
    assert summary2["not_backfilled"] == 1
    assert env2.http.requests == []


def test_process_backfill_yields_to_financial_job(issuer_db):
    """待機中の財務抽出ジョブがあれば埋め戻しも譲る。"""
    from app.edinet_financials import ensure_financial_schema
    ensure_financial_schema(issuer_db)
    issuer_db.execute(
        "INSERT INTO edinet_financial_jobs"
        "(stock_code, status, requested_at)"
        " VALUES ('9999', 'pending', now())")
    issuer_db.commit()
    _seed_targets(issuer_db, ["9999"])
    _doc(issuer_db, "S100LVH001", "350", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code=None)
    env = _Env()
    env.http.responses["documents.json"] = _documents_payload([])
    summary = _process(env)
    assert summary["yielded"] is True
    assert summary["backfilled_days"] == 0
    assert env.http.requests == []
