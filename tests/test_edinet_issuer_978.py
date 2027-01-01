"""Issue #978: EDINET蓄積の段階2（発行者提出の別書類種別）。

180/190・220/230・235/236・140/150・030/040・080/090/100を、
登録銘柄分について書類単位で蓄積する。書類CSVの全行（監査
報告書CSVを含む。住所系の要素だけ除外）を要素ID・コンテキスト・
単位・値のまま保持し、画面表示・AI文脈への供給はしない。
090はCSV・XBRLとも無いため、CSVなしとして状態を記録する。

要素ID・コンテキスト・単位は2027-01-01に各書類種別の標本で
実物確認した形に沿う（値は見ていない）。
"""
import asyncio
import csv
import io
import json
import zipfile
from datetime import datetime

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


def _csv_bytes(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t",
                        lineterminator="\r\n")
    writer.writerow(HEADER)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-16")


def _zip_bytes(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, rows in files:
            archive.writestr(name, _csv_bytes(rows))
    return buffer.getvalue()


def _row(element, value, context="FilingDateInstant", unit="－",
         item="項目"):
    return [element, item, context, "当期", "その他", "時点",
            unit, "－" if unit == "－" else unit, value]


@pytest.fixture()
def issuer_db(analysis_db):  # noqa: F811
    from app.edinet_issuer_store import ensure_issuer_schema
    ensure_issuer_schema(analysis_db)
    for table in ("edinet_issuer_document_rows",
                  "edinet_issuer_documents",
                  "edinet_issuer_document_targets"):
        analysis_db.execute(f"TRUNCATE {table} CASCADE")
    analysis_db.commit()
    yield analysis_db
    for table in ("edinet_issuer_document_rows",
                  "edinet_issuer_documents",
                  "edinet_issuer_document_targets"):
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


def _seed_target(conn, code="9999"):
    from app.edinet_issuer_store import sync_issuer_targets
    sync_issuer_targets(conn, [code])
    conn.commit()


def _doc(conn, doc_id, doc_type="180", **overrides):
    overrides.setdefault("doc_type_code", doc_type)
    overrides.setdefault(
        "submit_datetime", datetime(2026, 6, 25, 15, 0))
    return _seed_document(conn, doc_id=doc_id, **overrides)


def _stored(conn, doc_id):
    return conn.execute(
        "SELECT * FROM edinet_issuer_documents WHERE doc_id = %s",
        (doc_id,)).fetchone()


def _stored_rows(conn, doc_id):
    return conn.execute(
        "SELECT * FROM edinet_issuer_document_rows"
        " WHERE doc_id = %s ORDER BY row_no", (doc_id,)).fetchall()


# ------------------------------------------------------------- 純粋関数: 解析

def test_doc_types_and_mapping_version():
    from app.edinet_issuer_store import (
        ISSUER_DOC_TYPES, ISSUER_MAPPING_VERSION)
    assert ISSUER_DOC_TYPES == (
        "030", "040", "080", "090", "100", "140", "150",
        "180", "190", "220", "230", "235", "236")
    assert ISSUER_MAPPING_VERSION == 1


def test_parse_zip_keeps_all_csv_rows_except_address():
    from app.edinet_issuer_csv import parse_issuer_document_zip
    content = _zip_bytes([
        ("XBRL_TO_CSV/jpaud-qrr-cc-001_E99999-000_2026-06-25_01.csv",
         [_row("jpaud_cor:AuditReportTextBlock", "<p>監査</p>")]),
        ("XBRL_TO_CSV/jpcrp-esr_cor-001_E99999-000_2026-06-25_01.csv",
         [_row("jpcrp-esr_cor:AddressOfRegisteredHeadquarter"
               "CoverPage", "住所の値"),
          _row("jpcrp-esr_cor:TelephoneNumberAddressOfRegistered"
               "HeadquarterCoverPage", "電話の値"),
          _row("jpcrp_cor:AddressMajorShareholders", "株主住所"),
          _row("jpcrp_cor:ContactPersonAddressCoverPage",
               "連絡先住所"),
          _row("jpcrp_cor:BusinessPolicyBusinessEnvironment"
               "IssuesToAddressEtcTextBlock", "<p>方針</p>"),
          _row("jpcrp-esr_cor:ReasonForFilingTextBlock",
               "<p>理由</p>"),
          [],
          _row("jpdei_cor:AmendmentFlagDEI", "false",
               unit="pure")]),
    ])
    rows = parse_issuer_document_zip(content)
    assert [r["element_id"] for r in rows] == [
        "jpaud_cor:AuditReportTextBlock",
        "jpcrp_cor:BusinessPolicyBusinessEnvironment"
        "IssuesToAddressEtcTextBlock",
        "jpcrp-esr_cor:ReasonForFilingTextBlock",
        "jpdei_cor:AmendmentFlagDEI",
    ]
    assert [r["row_no"] for r in rows] == [0, 1, 2, 3]
    assert rows[0]["csv_file_name"].startswith(
        "XBRL_TO_CSV/jpaud-qrr-cc-001")
    assert rows[3]["unit_id"] == "pure"
    assert rows[3]["value_text"] == "false"
    assert rows[3]["context_id"] == "FilingDateInstant"


def test_parse_zip_joins_extra_value_columns():
    from app.edinet_issuer_csv import parse_issuer_document_zip
    row = _row("jpcrp_cor:SomeTextBlock", "前半")
    row.append("後半")
    rows = parse_issuer_document_zip(_zip_bytes([("a.csv", [row])]))
    assert rows[0]["value_text"] == "前半\t後半"


@pytest.mark.parametrize("content", [b"not a zip", b""])
def test_parse_zip_rejects_non_zip(content):
    from app.edinet_issuer_csv import parse_issuer_document_zip
    with pytest.raises(ValueError):
        parse_issuer_document_zip(content)


def test_parse_zip_rejects_zip_without_csv():
    from app.edinet_issuer_csv import parse_issuer_document_zip
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "x")
    with pytest.raises(ValueError):
        parse_issuer_document_zip(buffer.getvalue())


def test_parse_zip_rejects_bad_header_and_short_row():
    from app.edinet_issuer_csv import parse_issuer_document_zip
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.csv", "a\tb\n1\t2\n".encode("utf-16"))
    with pytest.raises(ValueError):
        parse_issuer_document_zip(buffer.getvalue())
    with pytest.raises(ValueError):
        parse_issuer_document_zip(
            _zip_bytes([("a.csv", [["only", "two"]])]))


# ------------------------------------------------------------- 対象銘柄の同期

def test_sync_targets_normalizes_and_deletes_removed(issuer_db):
    from app.edinet_issuer_store import sync_issuer_targets
    assert sync_issuer_targets(
        issuer_db, ["99990", "8888", "9999", None, ""]) == 2
    issuer_db.commit()
    codes = [r["stock_code"] for r in issuer_db.execute(
        "SELECT stock_code FROM edinet_issuer_document_targets"
        " ORDER BY stock_code").fetchall()]
    assert codes == ["8888", "9999"]
    assert sync_issuer_targets(issuer_db, ["9999"]) == 1
    issuer_db.commit()
    codes = [r["stock_code"] for r in issuer_db.execute(
        "SELECT stock_code FROM edinet_issuer_document_targets"
    ).fetchall()]
    assert codes == ["9999"]
    assert sync_issuer_targets(issuer_db, []) == 0
    issuer_db.commit()
    assert issuer_db.execute(
        "SELECT count(*) AS n FROM edinet_issuer_document_targets"
    ).fetchone()["n"] == 0


def test_ensure_schema_via_edinet_index(issuer_db):
    from app import edinet_index
    for table in ("edinet_issuer_document_rows",
                  "edinet_issuer_documents",
                  "edinet_issuer_document_targets"):
        issuer_db.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    issuer_db.commit()
    edinet_index.ensure_schema(issuer_db)
    edinet_index.ensure_schema(issuer_db)  # 冪等
    issuer_db.commit()
    tables = {r["table_name"] for r in issuer_db.execute(
        "SELECT table_name FROM information_schema.tables"
        " WHERE table_schema = 'public'").fetchall()}
    assert {"edinet_issuer_document_targets",
            "edinet_issuer_documents",
            "edinet_issuer_document_rows"} <= tables


# ------------------------------------------------------------- 蓄積の実行

def test_process_stores_rows_and_statuses(issuer_db):
    _seed_target(issuer_db)
    _doc(issuer_db, "S100OK01", "180")
    _doc(issuer_db, "S100NOCSV", "090", csv_flag=False,
         xbrl_flag=False,
         submit_datetime=datetime(2026, 6, 26, 15, 0))
    _doc(issuer_db, "S100WITHD", "140", withdrawal_status="1",
         submit_datetime=datetime(2026, 6, 27, 15, 0))
    _doc(issuer_db, "S100GONE1", "235",
         submit_datetime=datetime(2026, 6, 28, 15, 0))
    _doc(issuer_db, "S100FAIL1", "220",
         submit_datetime=datetime(2026, 6, 29, 15, 0))
    _doc(issuer_db, "S100ANNUA", "120",
         submit_datetime=datetime(2026, 6, 30, 15, 0))
    _doc(issuer_db, "S100OTHER", "180", stock_code="8888",
         sec_code="88880",
         submit_datetime=datetime(2026, 7, 1, 15, 0))
    env = _Env()
    env.http.responses["S100OK01"] = _FakeResponse(content=_zip_bytes([
        ("main.csv", [
            _row("jpcrp-esr_cor:ReasonForFilingTextBlock",
                 "<p>理由</p>"),
            _row("jpcrp-esr_cor:AddressOfRegisteredHeadquarter"
                 "CoverPage", "住所の値"),
        ])]))
    env.http.responses["S100GONE1"] = _FakeResponse(
        content=json.dumps(
            {"metadata": {"status": "404"}}).encode(),
        content_type="application/json")
    env.http.responses["S100FAIL1"] = _FakeResponse(status_code=500)
    summary = _process(env, interval_seconds=1)
    assert summary["status"] == "failed"
    assert summary["processed"] == 5
    assert summary["succeeded"] == 1
    assert summary["failed"] == 1
    assert summary["unavailable"] == 1
    assert summary["no_csv"] == 1
    assert summary["withdrawn"] == 1
    assert summary["remaining"] == 0
    assert env.sleeps == [1, 1]  # 取得3件の間隔
    assert [r["doc_id"] for r in env.http.requests] == [
        "S100OK01", "S100GONE1", "S100FAIL1"]
    ok = _stored(issuer_db, "S100OK01")
    assert ok["status"] == "ok"
    assert ok["row_count"] == 1
    assert ok["mapping_version"] == 1
    rows = _stored_rows(issuer_db, "S100OK01")
    assert [r["element_id"] for r in rows] == [
        "jpcrp-esr_cor:ReasonForFilingTextBlock"]
    assert _stored(issuer_db, "S100NOCSV")["status"] == "no_csv"
    assert _stored(issuer_db, "S100WITHD")["status"] == "withdrawn"
    assert _stored(issuer_db, "S100GONE1")["status"] == "unavailable"
    failed = _stored(issuer_db, "S100FAIL1")
    assert failed["status"] == "failed"
    assert failed["attempts"] == 1
    assert _stored(issuer_db, "S100ANNUA") is None
    assert _stored(issuer_db, "S100OTHER") is None
    assert TEST_KEY not in str(summary)
    assert TEST_KEY not in str(env.events)
    assert "Subscription-Key" not in str(env.events)


def test_process_is_idempotent_and_retries_failed_after_delay(
        issuer_db):
    _seed_target(issuer_db)
    _doc(issuer_db, "S100OK01", "180")
    _doc(issuer_db, "S100FAIL1", "220",
         submit_datetime=datetime(2026, 6, 26, 15, 0))
    env = _Env()
    env.http.responses["S100OK01"] = _FakeResponse(content=_zip_bytes([
        ("main.csv", [_row("jpcrp-esr_cor:ReasonForFilingTextBlock",
                           "<p>理由</p>")])]))
    env.http.responses["S100FAIL1"] = _FakeResponse(status_code=500)
    _process(env)
    env2 = _Env()
    summary = _process(env2)
    # 成功分は再取得せず、失敗分は再試行間隔内なので触らない。
    assert summary["processed"] == 0
    assert env2.http.requests == []
    issuer_db.execute(
        "UPDATE edinet_issuer_documents"
        " SET last_attempt_at = now() - interval '2 days'"
        " WHERE doc_id = 'S100FAIL1'")
    issuer_db.commit()
    env3 = _Env()
    env3.http.responses["S100FAIL1"] = _FakeResponse(
        content=_zip_bytes([("main.csv", [
            _row("jpcrp-sbr_cor:SomeTextBlock", "<p>本文</p>")])]))
    summary = _process(env3)
    assert summary["succeeded"] == 1
    stored = _stored(issuer_db, "S100FAIL1")
    assert stored["status"] == "ok"
    assert stored["attempts"] == 2
    assert len(_stored_rows(issuer_db, "S100FAIL1")) == 1


def test_process_refetches_outdated_mapping_version(issuer_db):
    _seed_target(issuer_db)
    _doc(issuer_db, "S100OK01", "180")
    env = _Env()
    env.http.responses["S100OK01"] = _FakeResponse(content=_zip_bytes([
        ("main.csv", [_row("jpcrp-esr_cor:ReasonForFilingTextBlock",
                           "<p>旧</p>")])]))
    _process(env)
    issuer_db.execute(
        "UPDATE edinet_issuer_documents SET mapping_version = 0"
        " WHERE doc_id = 'S100OK01'")
    issuer_db.commit()
    env2 = _Env()
    env2.http.responses["S100OK01"] = _FakeResponse(
        content=_zip_bytes([("main.csv", [
            _row("jpcrp-esr_cor:ReasonForFilingTextBlock",
                 "<p>新</p>"),
            _row("jpcrp-esr_cor:OtherTextBlock", "<p>他</p>")])]))
    summary = _process(env2)
    assert summary["succeeded"] == 1
    rows = _stored_rows(issuer_db, "S100OK01")
    assert [r["value_text"] for r in rows] == ["<p>新</p>", "<p>他</p>"]
    assert _stored(issuer_db, "S100OK01")["mapping_version"] == 1


def test_process_max_documents_and_oldest_first(issuer_db):
    _seed_target(issuer_db)
    _doc(issuer_db, "S100NEW01", "180",
         submit_datetime=datetime(2026, 6, 27, 15, 0))
    _doc(issuer_db, "S100OLD01", "180",
         submit_datetime=datetime(2026, 6, 25, 15, 0))
    env = _Env()
    for doc_id in ("S100OLD01", "S100NEW01"):
        env.http.responses[doc_id] = _FakeResponse(
            content=_zip_bytes([("main.csv", [
                _row("jpcrp-esr_cor:ReasonForFilingTextBlock",
                     "<p>理由</p>")])]))
    summary = _process(env, max_documents=1)
    assert summary["processed"] == 1
    assert summary["remaining"] == 1
    assert [r["doc_id"] for r in env.http.requests] == ["S100OLD01"]


def test_process_yields_to_pending_financial_job(issuer_db):
    _seed_target(issuer_db)
    _doc(issuer_db, "S100OK01", "180")
    _doc(issuer_db, "S100OK02", "180",
         submit_datetime=datetime(2026, 6, 26, 15, 0))
    env = _Env()
    for doc_id in ("S100OK01", "S100OK02"):
        env.http.responses[doc_id] = _FakeResponse(
            content=_zip_bytes([("main.csv", [
                _row("jpcrp-esr_cor:ReasonForFilingTextBlock",
                     "<p>理由</p>")])]))

    class _InsertingHttp:
        """1件目の取得後に財務抽出ジョブが入る状況を作る。"""
        def __init__(self, inner):
            self.inner = inner

        def namespace(self):
            inner = self.inner.namespace()
            factory = inner.AsyncClient

            class _Client(factory):
                async def get(self, url, params=None, headers=None,
                              **kw):
                    response = await super().get(
                        url, params=params, headers=headers, **kw)
                    conn = _db_factory()
                    try:
                        from app.edinet_financial_store import (
                            ensure_financial_schema)
                        ensure_financial_schema(conn)
                        conn.execute(
                            "INSERT INTO edinet_financial_jobs"
                            "(stock_code, status)"
                            " VALUES ('9999', 'pending')")
                        conn.commit()
                    finally:
                        conn.close()
                    return response
            inner.AsyncClient = _Client
            return inner

    summary = _process(
        env, httpx_module=_InsertingHttp(env.http).namespace())
    assert summary["processed"] == 1
    assert summary["yielded"] is True
    assert summary["remaining"] == 1


def test_process_skipped_without_key_or_db(monkeypatch):
    env = _Env()
    monkeypatch.delenv("EDINET_API_KEY", raising=False)
    summary = _process(env, api_key=None)
    assert summary["status"] == "skipped"
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    summary = _process(env, db=None)
    assert summary["status"] == "skipped"


def test_coverage_counts_by_type_and_status(issuer_db):
    from app.edinet_issuer_store import coverage
    _seed_target(issuer_db)
    _doc(issuer_db, "S100OK01", "180")
    _doc(issuer_db, "S100NOCSV", "090", csv_flag=False,
         xbrl_flag=False,
         submit_datetime=datetime(2026, 6, 26, 15, 0))
    _doc(issuer_db, "S100WAIT1", "235",
         submit_datetime=datetime(2026, 6, 27, 15, 0))
    env = _Env()
    env.http.responses["S100OK01"] = _FakeResponse(content=_zip_bytes([
        ("main.csv", [_row("jpcrp-esr_cor:ReasonForFilingTextBlock",
                           "<p>理由</p>")])]))
    _process(env, max_documents=2)
    result = {(r["doc_type_code"], r["status"]): r["documents"]
              for r in coverage(issuer_db)}
    assert result[("180", "ok")] == 1
    assert result[("090", "no_csv")] == 1
    assert result[("235", "not_started")] == 1


def test_nightly_apply_syncs_targets(db, issuer_db):
    """夜間反映（apply_jquants_updates）が登録銘柄を対象へ同期する。"""
    from app.jquants_apply import apply_jquants_updates
    db.execute(
        "INSERT INTO stocks(code, name) VALUES ('9999', '架空商事')")
    db.execute(
        "INSERT INTO stocks(code, name) VALUES ('8888', '架空工業')")
    db.commit()
    apply_jquants_updates(db, issuer_db)
    codes = [r["stock_code"] for r in issuer_db.execute(
        "SELECT stock_code FROM edinet_issuer_document_targets"
        " ORDER BY stock_code").fetchall()]
    assert codes == ["8888", "9999"]
    db.execute("DELETE FROM stocks WHERE code = '8888'")
    db.commit()
    apply_jquants_updates(db, issuer_db)
    codes = [r["stock_code"] for r in issuer_db.execute(
        "SELECT stock_code FROM edinet_issuer_document_targets"
    ).fetchall()]
    assert codes == ["9999"]


def test_job_loop_calls_issuer_process(monkeypatch):
    from app import edinet_financials, edinet_index
    calls = []

    async def fake_financial(**kwargs):
        return {"status": "ok", "processed": 0, "succeeded": 0,
                "failed": 0, "reason": None}

    async def fake_issuer(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return {"status": "skipped", "processed": 0,
                    "reason": "対象書類の蓄積をスキップしました"}
        return {"status": "ok", "processed": 0, "reason": None}

    monkeypatch.setattr(
        edinet_financials, "process_pending_jobs", fake_financial)
    events = []
    monkeypatch.setattr(
        edinet_index, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            (event, severity, attrs.get("reason"))))
    sleeps = {"count": 0}

    async def fake_job_sleep(seconds):
        sleeps["count"] += 1
        if sleeps["count"] >= 2:
            raise asyncio.CancelledError

    async def no_sleep(seconds):
        return None

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(edinet_index._job_loop(
            db=None, api_key=TEST_KEY, interval_seconds=0,
            sleep=no_sleep, job_poll_seconds=5,
            job_sleep=fake_job_sleep, issuer_process=fake_issuer))
    assert len(calls) == 2
    assert events == [(
        "edinet_issuer_documents.job_loop_skipped", "WARNING",
        "対象書類の蓄積をスキップしました")]


def test_process_http_variants(issuer_db):
    _seed_target(issuer_db)
    _doc(issuer_db, "S100H4041", "180")
    _doc(issuer_db, "S100J5001", "180",
         submit_datetime=datetime(2026, 6, 26, 15, 0))
    _doc(issuer_db, "S100BADZ1", "180",
         submit_datetime=datetime(2026, 6, 27, 15, 0))
    _doc(issuer_db, "S100CONN1", "180",
         submit_datetime=datetime(2026, 6, 28, 15, 0))
    env = _Env()
    env.http.responses["S100H4041"] = _FakeResponse(status_code=404)
    env.http.responses["S100J5001"] = _FakeResponse(
        content=json.dumps(
            {"metadata": {"status": "500"}}).encode(),
        content_type="application/json")
    env.http.responses["S100BADZ1"] = _FakeResponse(
        content=b"not a zip")
    import httpx
    env.http.responses["S100CONN1"] = httpx.ConnectError("boom")
    summary = _process(env)
    assert summary["unavailable"] == 1
    assert summary["failed"] == 3
    assert _stored(issuer_db, "S100H4041")["status"] == "unavailable"
    for doc_id in ("S100J5001", "S100BADZ1", "S100CONN1"):
        assert _stored(issuer_db, doc_id)["status"] == "failed"
    assert TEST_KEY not in str(env.events)


def test_process_skipped_when_locked(issuer_db):
    from app.edinet_issuer_jobs import ISSUER_LOCK_KEY
    issuer_db.execute("SELECT pg_advisory_lock(%s)",
                      (ISSUER_LOCK_KEY,))
    issuer_db.commit()
    try:
        summary = _process(_Env())
    finally:
        issuer_db.execute("SELECT pg_advisory_unlock(%s)",
                          (ISSUER_LOCK_KEY,))
        issuer_db.commit()
    assert summary["status"] == "skipped"
    assert "実行中" in summary["reason"]


def test_process_failed_when_db_unavailable():
    def broken_factory():
        raise RuntimeError("boom")
    summary = _process(_Env(), db=broken_factory)
    assert summary["status"] == "failed"
    assert "RuntimeError" in summary["reason"]


def test_main_coverage_and_process(issuer_db, monkeypatch, capsys):
    from app import edinet_issuer_jobs as jobs
    from test_edinet_financials_432 import _analysis_test_db_url
    _seed_target(issuer_db)
    _doc(issuer_db, "S100OK01", "180")
    monkeypatch.setenv(
        "ANALYSIS_DATABASE_URL", _analysis_test_db_url())
    assert jobs.main(["coverage"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "coverage": [{
            "doc_type_code": "180", "status": "not_started",
            "documents": 1, "rows": 0}],
        "not_backfilled": []}

    async def fake_process(**kwargs):
        assert kwargs["max_documents"] == 3
        return {"status": "ok", "processed": 0}
    monkeypatch.setattr(
        jobs, "process_issuer_documents", fake_process)
    assert jobs.main(
        ["process", "--max-documents", "3"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"

    monkeypatch.delenv("ANALYSIS_DATABASE_URL")
    assert jobs.main(["coverage"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "skipped"
