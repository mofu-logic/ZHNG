"""Issue #986: 訂正公開買付報告書の対応付けと対質問回答報告書。

#983の本番反映後の実測で、280は対象会社コードが全件空で
親書類（270）には対象会社コードがあること、310（対質問回答
報告書）は提出者が買付者で対象会社コードが対象会社を指す
ことを確認した。280は親書類の対象会社コードで対応付けし、
310を第三者提出分の対象種別へ加える。
"""
import asyncio
import csv
import io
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
JST = timezone(timedelta(hours=9))


def _zip_bytes():
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t",
                        lineterminator="\r\n")
    writer.writerow(HEADER)
    writer.writerow(["jptoo-tor_cor:NameOfIssuer", "項目",
                     "FilingDateInstant", "当期", "その他", "時点",
                     "－", "－", "架空商事"])
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            "main.csv", buffer.getvalue().encode("utf-16"))
    return out.getvalue()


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

    async def sleep(self, seconds):
        pass

    def emit(self, event, severity="INFO", **attrs):
        self.events.append(event)


def _process(env):
    from app.edinet_issuer_jobs import process_issuer_documents
    return asyncio.run(process_issuer_documents(
        db=_db_factory, api_key=TEST_KEY, interval_seconds=0,
        sleep=env.sleep, httpx_module=env.http.namespace(),
        emit_event=env.emit))


def _doc(conn, doc_id, doc_type, **overrides):
    overrides.setdefault("doc_type_code", doc_type)
    overrides.setdefault(
        "submit_datetime", datetime(2026, 6, 25, 15, 0, tzinfo=JST))
    return _seed_document(conn, doc_id=doc_id, **overrides)


def test_doc_types_include_310():
    from app.edinet_issuer_store import THIRD_PARTY_DOC_TYPES
    assert THIRD_PARTY_DOC_TYPES == (
        "240", "250", "260", "270", "280", "290", "300", "310",
        "350", "360")


def test_process_accumulates_280_via_parent_and_310(issuer_db):
    from app.edinet_issuer_store import (
        not_backfilled, sync_issuer_targets)
    sync_issuer_targets(issuer_db, ["9999"])
    issuer_db.commit()
    # 発行者本人の提出書類（EDINETコードと銘柄コードの組）
    _doc(issuer_db, "S100ISSUER", "120", edinet_code="E99999",
         sec_code="99990", stock_code="9999")
    # 親書類270は対象会社コードあり、訂正280は空
    _doc(issuer_db, "S100TOB270", "270", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code="E99999")
    _doc(issuer_db, "S100TOB280", "280", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code=None,
         parent_doc_id="S100TOB270",
         submit_datetime=datetime(2026, 6, 26, 15, 0, tzinfo=JST))
    # 310は提出者が買付者、対象会社コードが対象会社
    _doc(issuer_db, "S100TOB310", "310", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code="E99999",
         parent_doc_id="S100TOB270",
         submit_datetime=datetime(2026, 6, 27, 15, 0, tzinfo=JST))
    # 親でも引けない280は未埋めとして数える
    _doc(issuer_db, "S100TOB281", "280", edinet_code="E11111",
         sec_code=None, stock_code=None,
         issuer_edinet_code=None, subject_edinet_code=None,
         parent_doc_id="S100MISSING",
         submit_datetime=datetime(2026, 6, 28, 15, 0, tzinfo=JST))
    assert not_backfilled(issuer_db) == [
        {"doc_type_code": "280", "documents": 1}]
    env = _Env()
    # 親でも引けない280の提出日は書類一覧の再取得対象になる
    env.http.responses["documents.json"] = _FakeResponse(
        content=b'{"metadata": {"status": "200"}, "results": []}',
        content_type="application/json")
    for doc_id in ("S100TOB270", "S100TOB280", "S100TOB310"):
        env.http.responses[doc_id] = _FakeResponse(
            content=_zip_bytes())
    summary = _process(env)
    assert summary["status"] == "ok"
    assert summary["succeeded"] == 3
    for doc_id in ("S100TOB270", "S100TOB280", "S100TOB310"):
        stored = issuer_db.execute(
            "SELECT stock_code, status FROM edinet_issuer_documents"
            " WHERE doc_id = %s", (doc_id,)).fetchone()
        assert stored == {"stock_code": "9999", "status": "ok"}
