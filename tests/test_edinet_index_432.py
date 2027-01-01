"""Issue #432 PR1: EDINET開示書類インデックス＋取得基盤。

仕様（Issue #432 と、PR1の範囲として合意した内容）:

1. EDINET API v2 書類一覧（documents.json?date=&type=2）を日付単位で
   取得し、開示書類インデックスを自前DBに蓄積する。書類本体の取得・
   抽出・AIツールはPR2の範囲で、ここでは扱わない。
2. インデックスは全書類種別を蓄積する（有報120・訂正130・半期160等を
   種別コードで保持し、検索時に絞る）。保持項目は docID、edinetCode、
   secCode、docTypeCode、periodStart/End、submitDateTime、csvFlag、
   legalStatus、parentDocID、提出者名、書類名など、PR2の検索
   （銘柄コード→有報・半期、訂正優先）に必要なもの。
3. 初期構築は過去10年分の日付走査で、再開可能（進捗をDBに保持し、
   中断しても続きから）。リクエスト間隔を空ける（既定1秒程度、
   設定可能）。
4. 取得失敗（HTTPエラー、429、JSON不正）は理由付きで扱い、進捗を
   進めない（次回再試行できる）。同一docIDの再取得は冪等
   （重複行を作らない。内容が変われば更新）。
5. secCode の形式（5桁等）に注意し、銘柄コード（4桁英数字）で
   検索できる正規化を入れる。
6. ログは既存の構造化ログの型に合わせ、キーやURLのクエリ
   （Subscription-Key）を含めない。キーの値を出力・記録・
   コミットに含めない（リポジトリはPUBLIC）。

構成（2026-12-11、ろじさん決定）:

7. EDINET解析データ基盤は、アプリ本体（web）とは別の compose
   サービス（コンテナ）として分ける。初期構築の走査や日次差分の
   負荷を本体webプロセスから切り離すため。日次差分は本体の
   夜間バッチへの相乗りではなく、解析サービスの側で定期実行する
   （初期構築の再開もサービス側）。
8. DBサーバーは同一（既存の db コンテナ）のまま、DBを分ける
   （解析用DBを新設）。スキーマ変更を本体マイグレーション
   （Alembic）と干渉させないため、解析用DBのスキーマ管理は
   本体Alembicに入れず、サービス側で持つ。
9. DBを跨いだJOINが将来必要になった場合は postgres_fdw で繋ぐ
   前提とし、銘柄コードをキーとして両側で揃えておく
   （FDW自体の導入は今はしない）。
10. 相談ツール側（PR2）は解析用DBへ銘柄コードで問い合わせる。
    PR1では、web側から解析用DBへ接続して銘柄コードで書類を
    検索できる読み取り経路まで含める（接続設定は環境変数、
    未設定・接続不可時は理由付きで扱い本体を落とさない）。
11. APIキーは解析サービス側だけが持つ（web側にキーを渡さない）。
    キー未設定時は取得をスキップし理由をログに残す
    （クラッシュしない）。
12. 構成の判断と理由は ADR として記録する（docs/adr/ の
    ガイドラインに従い、PRに含める）。compose サービスの追加に
    伴い、リソース上限・再起動方針・ポート非公開など既存
    サイドカー（pdf-converter）の型に合わせる。デプロイ手順
    （解析用DBの作成を含む）はPR本文に明記する。

テスト作成時に固定した振る舞い（仕様の細部）:

- 取得範囲は「前回取得日を含む」。日次差分は01:00に当日分を
  取得するため、当日中に提出された書類は翌日の再取得で拾う必要が
  ある。再取得は冪等なので、前回取得日をもう一度取得してから
  当日まで進む。初期構築の再開も同じく、進捗日を含めて再開する。
- 進捗が無い状態で日次差分が呼ばれたら、理由付きでスキップする
  （初期構築が先。常駐サービスは起動時に初期構築の再開を行う）。
- 初期構築の開始日は「当日の10年前の同日」（2月29日は2月28日）。
  終了日は当日。両端を含む。
- 初期構築と日次差分が同時に走らないよう、解析用DBの
  アドバイザリロックで排他し、取れなければ理由付きでスキップする。
- 本体の夜間バッチ・手動取得ではEDINETを取得しない。
- 解析用DB名は stock_analysis（EDINET専用ではなく解析データ
  全般の置き場として。理由はADRに残すこと）。接続は環境変数
  ANALYSIS_DATABASE_URL。未設定時は理由付きでスキップ／
  利用不可として扱い、クラッシュしない。
- サービスは web と同じイメージを使い、compose の command で
  切り替える（コードと正規化・検索の型を二重に持たないため。
  キーは環境変数としてサービス側にだけ渡す）。
- モジュール実行の終了コードは、成功0・失敗／スキップ1。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:

- 入口は ``web/app/edinet_index.py``。取得定数は実体
  ``app.edinet_index_fetch`` の
  ``DOCUMENTS_URL = "https://api.edinet-fsa.go.jp/api/v2/documents.json"``、
  ``DEFAULT_INTERVAL_SECONDS = 1.0``、``ADVISORY_LOCK_KEY``（int）
  を参照する（#615: 入口から再エクスポートしない）。
- 純粋関数 ``normalize_stock_code(sec_code) -> str | None``:
  5桁で末尾が "0" なら先頭4桁、4桁はそのまま、それ以外の非空は
  大文字化して保持、None／空は None。前後空白は除去し大文字化する。
- 純粋関数 ``parse_documents_payload(payload) -> list[dict]``:
  metadata.status が "200" でない、results が無い／リストでない、
  docID が無い行がある、日付・日時が不正な場合は理由付き
  ``ValueError``。返却dictのキーは doc_id、edinet_code、sec_code
  （生値）、stock_code（正規化済み）、doc_type_code、period_start
  （date|None）、period_end（date|None）、submit_datetime
  （JSTのaware datetime|None）、filer_name、doc_description、
  parent_doc_id、csv_flag（bool）、xbrl_flag（bool）、legal_status、
  withdrawal_status。未知の項目は無視し、任意項目の欠落は
  None（フラグは False）にする。
- ``ensure_schema(conn)``: 解析用DBにテーブル
  ``edinet_documents``（doc_id が主キー、上記dictと同名の列。
  stock_code に検索用インデックス）と ``edinet_index_progress``
  （id=1 の単一行、last_fetched_date、updated_at）を冪等に作る。
  本体Alembicには入れない。build／daily／serve は実行前に
  ensure_schema を通す。
- ``async build_edinet_index(*, db=None, api_key=None, today=None,
  interval_seconds=DEFAULT_INTERVAL_SECONDS, sleep=None) -> dict`` と
  ``async sync_edinet_index_daily(...)``（同じ引数）。
  db は接続ファクトリ（省略時は環境変数 ANALYSIS_DATABASE_URL へ
  接続。未設定なら理由付きスキップ）、api_key 省略時は環境変数
  EDINET_API_KEY、today 省略時は現在時刻（JST）の日付、
  sleep 省略時は呼び出し時点の asyncio.sleep。リクエスト間隔は
  リクエストの間だけ空け、最後の後には空けない。
  返却dictは status（"ok"／"skipped"／"failed"）、fetched_days、
  stored_documents（upsertした件数）、from_date、to_date、reason
  （成功時は None）を含む。失敗・スキップでも例外は投げない。
- ``app.edinet_index_serve.next_daily_sync_at(now) -> datetime``:
  次の01:00 JST（#615: 入口から再エクスポートしない）。
  ``async serve(*, db=None, api_key=None,
  interval_seconds=DEFAULT_INTERVAL_SECONDS, sleep=None,
  now_fn=None, max_cycles=None)``: 常駐ループ。起動時に
  初期構築（再開含む）を1回実行し、その後は毎日01:00 JSTに
  日次差分を実行する。1回の失敗・スキップでループを落とさない。
  now_fn 省略時は現在時刻（JST）、max_cycles は日次差分の
  実行回数の上限（テスト用。省略時は無制限）。
- ``search_edinet_documents(conn, stock_code, doc_type_codes=None)
  -> list[dict]``: 銘柄コード（正規化して照合。小文字・5桁末尾0も
  可）で検索し、doc_type_codes 指定時はその種別だけに絞る。
  submit_datetime の降順で、parse と同じキーのdictを返す。
- ``search_edinet_documents_from_env(stock_code,
  doc_type_codes=None) -> dict``: web側の読み取り経路。
  環境変数 ANALYSIS_DATABASE_URL を呼び出し時点で読む。
  返却は {"status": "ok", "documents": [...]} または
  {"status": "unavailable", "reason": ..., "documents": []}。
  未設定・接続不可・テーブル未作成では例外を投げず理由を返し、
  reason に接続URLやパスワードを含めない。
- ``main(argv=None) -> int``: ``python -m app.edinet_index`` の入口。
  サブコマンド build（初期構築／再開を1回）・sync-daily
  （日次差分を1回）・serve（常駐。compose の command はこれ）。
  ``--interval-seconds`` で間隔を設定できる。構造化ログを
  標準出力へ出す設定を行い（本体DBの app_logs へは書かない）、
  キーやクエリ文字列を標準出力・標準エラーに出さない。
- HTTP取得の差し替え境界は ``app.edinet_index.httpx``
  （fetch_service と同じく ``httpx.AsyncClient`` のコンテキスト
  マネージャ経由）。キーはクエリパラメータ Subscription-Key で渡す。
- ログは ``app.edinet_index.emit_event`` 経由で、イベント
  edinet_index.started（kind="initial"／"daily"、from_date／to_date
  はISO文字列）、edinet_index.finished（kind、fetched_days、
  stored_documents）、edinet_index.skipped（severity=WARNING、kind、
  reason）、edinet_index.failed（severity=ERROR、kind、date は
  ISO文字列、reason）。reason にキー・Subscription-Key・
  クエリ付きURLを含めない（httpx例外の文字列をそのまま出さない）。
- compose: サービス ``edinet-index`` を追加する。web と同じ
  イメージ（build: ./web）で command は
  ``python -m app.edinet_index serve``、環境変数は
  EDINET_API_KEY と ANALYSIS_DATABASE_URL（stock_analysis を指す）、
  db の healthcheck へ depends_on、restart: unless-stopped、
  mem_limit／cpus の上限、ポートは公開しない。web には
  ANALYSIS_DATABASE_URL だけを渡し、EDINET_API_KEY は渡さない。
  .env.example には空の EDINET_API_KEY= を追加する。
- ADR: docs/adr/011-*.md（Accepted）を追加し、READMEの一覧にも
  載せる。別サービス化・解析用DB分離・スキーマ管理を
  本体Alembicに入れないこと・将来の postgres_fdw 前提と
  銘柄コードをキーに揃えること・キーをサービス側だけに持つこと
  と、その理由を記録する。

実ネットワーク・実時刻には依存しない。httpxはフェイク、today と
sleep と now_fn は注入、fetch_all 連携は freeze_fetch_time で
固定する。解析用テストDBは TEST_DATABASE_URL のDB名に
"_analysis" を付けたDBをテスト側で作って使う（本体DBとは別）。

Red の確認（想定）: 現行コードには edinet_index モジュールも
解析用DBのスキーマも compose サービスも ADR も無いため、各テストは
モジュール不存在・サービス記載不存在・ADR不存在で失敗する想定。
セットアップ由来のエラーでは失敗しないこと。
"""
import asyncio
import json
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from app.edinet_index_fetch import (
    ADVISORY_LOCK_KEY,
    DEFAULT_INTERVAL_SECONDS,
    DOCUMENTS_URL,
)
from app.edinet_index_serve import next_daily_sync_at
from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    WEB_DIR,
    freeze_fetch_time,
    scratch_db_url,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_KEY = "test-edinet-key-0000"
TODAY = date(2026, 6, 26)


def _require_edinet_module():
    """edinet_index モジュールと公開関数の存在を明示的に失敗させる。"""
    try:
        from app import edinet_index
    except Exception as e:
        raise AssertionError(
            "app.edinet_index モジュールがありません"
            f"（実体の置き場所の契約）: {e}")
    for name in ("normalize_stock_code", "parse_documents_payload",
                 "ensure_schema", "build_edinet_index",
                 "sync_edinet_index_daily", "serve",
                 "search_edinet_documents",
                 "search_edinet_documents_from_env", "main"):
        assert hasattr(edinet_index, name), (
            f"app.edinet_index に {name} がありません")
    return edinet_index


# ------------------------------------------------------------------ fixtures


def _doc(doc_id="S100TEST1", **overrides):
    """EDINET書類一覧APIのresults 1件分の形（実物の項目名）。"""
    doc = {
        "seqNumber": 1,
        "docID": doc_id,
        "edinetCode": "E99999",
        "secCode": "99990",
        "JCN": "1234567890123",
        "filerName": "テスト自動車株式会社",
        "fundCode": None,
        "ordinanceCode": "010",
        "formCode": "030000",
        "docTypeCode": "120",
        "periodStart": "2025-04-01",
        "periodEnd": "2026-03-31",
        "submitDateTime": "2026-06-25 15:00",
        "docDescription": "有価証券報告書－第100期(2025/04/01－2026/03/31)",
        "issuerEdinetCode": None,
        "subjectEdinetCode": None,
        "subsidiaryEdinetCode": None,
        "currentReportReason": None,
        "parentDocID": None,
        "opeDateTime": None,
        "withdrawalStatus": "0",
        "docInfoEditStatus": "0",
        "disclosureStatus": "0",
        "xbrlFlag": "1",
        "pdfFlag": "1",
        "attachDocFlag": "0",
        "englishDocFlag": "0",
        "csvFlag": "1",
        "legalStatus": "0",
    }
    doc.update(overrides)
    return doc


def _payload(docs, status="200", message="OK"):
    return {
        "metadata": {
            "title": "提出された書類を把握するためのAPI",
            "parameter": {"date": "2026-06-25", "type": "2"},
            "resultset": {"count": len(docs)},
            "processDateTime": "2026-06-26 01:00",
            "status": status,
            "message": message,
        },
        "results": docs,
    }


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(
            payload, ensure_ascii=False)

    def json(self):
        if self._payload is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


class _FakeEdinetHttp:
    """edinet_index.httpx の差し替え。日付ごとの応答／例外を返す。"""

    def __init__(self):
        self.responses = {}   # "YYYY-MM-DD" -> _FakeResponse | Exception
        self.requests = []    # {"url", "params", "date"}
        self.client_kwargs = []

    def requested_dates(self):
        return [r["date"] for r in self.requests]

    def async_client_factory(self):
        fake = self

        class _FakeAsyncClient:
            def __init__(self, **kwargs):
                fake.client_kwargs.append(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, params=None, headers=None, **kwargs):
                merged = dict(parse_qs(urlparse(str(url)).query))
                merged = {k: v[0] for k, v in merged.items()}
                if params:
                    merged.update({k: str(v) for k, v in params.items()})
                fake.requests.append({
                    "url": str(url), "params": merged,
                    "date": merged.get("date"),
                })
                outcome = fake.responses.get(
                    merged.get("date"),
                    _FakeResponse(payload=_payload([])))
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

        return _FakeAsyncClient

    def namespace(self):
        return SimpleNamespace(
            AsyncClient=self.async_client_factory(),
            HTTPError=httpx.HTTPError,
            RequestError=httpx.RequestError,
            TimeoutException=httpx.TimeoutException,
            ConnectError=httpx.ConnectError,
        )


@pytest.fixture()
def edinet_env(monkeypatch):
    """httpx と emit_event を差し替え、取得・ログ・sleepを捕捉する。

    モジュール不在はフィクスチャの ERROR ではなく、各テスト本体の
    _require_edinet_module() で失敗させる（赤の理由を明確にする）。
    """
    try:
        from app import edinet_index
    except Exception:
        edinet_index = None
    http = _FakeEdinetHttp()
    events = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    if edinet_index is not None:
        monkeypatch.setattr(edinet_index, "httpx", http.namespace())
        monkeypatch.setattr(
            edinet_index, "emit_event",
            lambda event, severity="INFO", **attrs: events.append(
                {"event": event, "severity": severity,
                 "attributes": dict(attrs)}))
    monkeypatch.delenv("EDINET_API_KEY", raising=False)
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    return SimpleNamespace(http=http, events=events, sleeps=sleeps,
                           sleep=fake_sleep)


def _analysis_test_db_url():
    """解析用テストDBのURL（本体テストDBとは別のDB）。"""
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    return scratch_db_url(f"{base}_analysis")


def _ensure_analysis_test_db():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_analysis"
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = "postgres"
    with psycopg.connect(make_conninfo(**parts),
                         autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (scratch,)).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{scratch}"')


@pytest.fixture()
def edinet_db():
    """解析用テストDBへの接続（スキーマ適用済み・空の状態）。

    モジュールが無い現行では ensure_schema を通さず、テーブルが
    あれば掃除だけする（赤の理由をテスト本体に残すため）。
    """
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    _ensure_analysis_test_db()
    conn = psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)
    try:
        from app import edinet_index
        edinet_index.ensure_schema(conn)
        conn.commit()
    except Exception:
        conn.rollback()
    existing = {
        row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'").fetchall()
    }
    for table in ("edinet_documents", "edinet_index_progress"):
        if table in existing:
            conn.execute(f"TRUNCATE {table}")
    conn.commit()
    yield conn
    conn.close()


def _db_factory():
    return psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)


def _seed_progress(conn, last_fetched):
    conn.execute(
        "INSERT INTO edinet_index_progress(id, last_fetched_date)"
        " VALUES (1, %s)"
        " ON CONFLICT(id) DO UPDATE"
        " SET last_fetched_date = EXCLUDED.last_fetched_date",
        (last_fetched,))
    conn.commit()


def _progress(conn):
    conn.commit()  # 他接続のコミットを見えるようにする
    row = conn.execute(
        "SELECT last_fetched_date FROM edinet_index_progress"
        " WHERE id = 1").fetchone()
    return row["last_fetched_date"] if row else None


def _documents(conn):
    conn.commit()
    return conn.execute(
        "SELECT * FROM edinet_documents ORDER BY doc_id").fetchall()


def _events(env, name):
    return [e for e in env.events if e["event"] == name]


def _assert_no_key_leak(env, *texts):
    for text in texts:
        assert TEST_KEY not in str(text)
        assert "Subscription-Key" not in str(text)
    for event in env.events:
        assert TEST_KEY not in str(event)
        assert "Subscription-Key" not in str(event)


def _run_daily(module, env, **kwargs):
    kwargs.setdefault("db", _db_factory)
    kwargs.setdefault("api_key", TEST_KEY)
    kwargs.setdefault("today", TODAY)
    kwargs.setdefault("sleep", env.sleep)
    return asyncio.run(module.sync_edinet_index_daily(**kwargs))


def _run_build(module, env, **kwargs):
    kwargs.setdefault("db", _db_factory)
    kwargs.setdefault("api_key", TEST_KEY)
    kwargs.setdefault("today", TODAY)
    kwargs.setdefault("sleep", env.sleep)
    return asyncio.run(module.build_edinet_index(**kwargs))


# ------------------------------------------------------------- 純粋関数


@pytest.mark.parametrize("sec_code,expected", [
    ("99990", "9999"),      # 5桁・末尾0 → 銘柄コード4桁
    ("130A0", "130A"),      # 英数字コード
    ("130a0", "130A"),      # 小文字は大文字化
    (" 99990 ", "9999"),    # 前後空白
    ("9999", "9999"),       # 既に4桁
    ("25935", "25935"),     # 5桁で末尾が0でない値は保持する
    (None, None),
    ("", None),
    ("   ", None),
])
def test_normalize_stock_code(sec_code, expected):
    module = _require_edinet_module()
    assert module.normalize_stock_code(sec_code) == expected


def test_parse_documents_payload_maps_all_fields_and_types():
    module = _require_edinet_module()
    docs = [
        _doc(),
        _doc("S100TEST2", docTypeCode="130", parentDocID="S100TEST1",
             submitDateTime="2026-06-26 10:30", csvFlag="0",
             docDescription="有価証券報告書の訂正報告書"),
        _doc("S100TEST3", docTypeCode="160", secCode="130A0",
             edinetCode="E88888", filerName="テスト部品株式会社",
             periodStart="2025-10-01", periodEnd="2026-03-31"),
        _doc("S100TEST4", docTypeCode="180", secCode=None,
             edinetCode="E77777", filerName="テスト投資法人",
             periodStart=None, periodEnd=None, legalStatus="1"),
    ]
    rows = module.parse_documents_payload(_payload(docs))
    # 全書類種別を蓄積する（種別で落とさない）。
    assert [r["doc_type_code"] for r in rows] == [
        "120", "130", "160", "180"]
    first = rows[0]
    assert first["doc_id"] == "S100TEST1"
    assert first["edinet_code"] == "E99999"
    assert first["sec_code"] == "99990"
    assert first["stock_code"] == "9999"
    assert first["period_start"] == date(2025, 4, 1)
    assert first["period_end"] == date(2026, 3, 31)
    assert first["submit_datetime"] == datetime(
        2026, 6, 25, 15, 0, tzinfo=first["submit_datetime"].tzinfo)
    assert first["submit_datetime"].utcoffset().total_seconds() == 9 * 3600
    assert first["filer_name"] == "テスト自動車株式会社"
    assert "有価証券報告書" in first["doc_description"]
    assert first["parent_doc_id"] is None
    assert first["csv_flag"] is True
    assert first["xbrl_flag"] is True
    assert first["legal_status"] == "0"
    assert first["withdrawal_status"] == "0"
    # 訂正は親書類を保持する（PR2の訂正優先に必要）。
    assert rows[1]["parent_doc_id"] == "S100TEST1"
    assert rows[1]["csv_flag"] is False
    # 英数字コードと secCode 無し（非上場等）。
    assert rows[2]["stock_code"] == "130A"
    assert rows[3]["sec_code"] is None
    assert rows[3]["stock_code"] is None
    assert rows[3]["period_start"] is None
    assert rows[3]["legal_status"] == "1"


def test_parse_documents_payload_empty_results():
    module = _require_edinet_module()
    assert module.parse_documents_payload(_payload([])) == []


def test_parse_documents_payload_missing_optional_fields():
    module = _require_edinet_module()
    rows = module.parse_documents_payload(
        _payload([{"docID": "S100TEST9", "docTypeCode": "120"}]))
    assert rows[0]["doc_id"] == "S100TEST9"
    assert rows[0]["sec_code"] is None
    assert rows[0]["stock_code"] is None
    assert rows[0]["submit_datetime"] is None
    assert rows[0]["csv_flag"] is False


@pytest.mark.parametrize("payload", [
    _payload([], status="401", message="APIキーが不正です"),
    _payload([], status="400", message="パラメータが不正です"),
    {"metadata": {"status": "200", "message": "OK"}},          # results無し
    {"metadata": {"status": "200"}, "results": {"docID": "x"}},  # 非リスト
    {"results": []},                                            # metadata無し
    ["not", "a", "dict"],
    _payload([{"docTypeCode": "120"}]),                         # docID無し
    _payload([_doc(periodStart="2025/04/01")]),                 # 日付不正
    _payload([_doc(submitDateTime="not-a-datetime")]),          # 日時不正
])
def test_parse_documents_payload_rejects_malformed(payload):
    module = _require_edinet_module()
    with pytest.raises(ValueError) as excinfo:
        module.parse_documents_payload(payload)
    assert str(excinfo.value)  # 理由付き


def test_parse_error_reason_includes_api_message():
    module = _require_edinet_module()
    with pytest.raises(ValueError) as excinfo:
        module.parse_documents_payload(
            _payload([], status="401", message="APIキーが不正です"))
    assert "401" in str(excinfo.value)
    assert "APIキーが不正です" in str(excinfo.value)


def test_module_constants():
    assert DOCUMENTS_URL == (
        "https://api.edinet-fsa.go.jp/api/v2/documents.json")
    assert DEFAULT_INTERVAL_SECONDS == 1.0


# ------------------------------------------------------------- 日次差分


def test_daily_without_progress_skips(edinet_db, edinet_env):
    module = _require_edinet_module()
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "skipped"
    assert summary["reason"]
    assert edinet_env.http.requests == []
    skipped = _events(edinet_env, "edinet_index.skipped")
    assert skipped and skipped[0]["severity"] == "WARNING"
    assert skipped[0]["attributes"]["kind"] == "daily"
    assert skipped[0]["attributes"]["reason"]


@pytest.mark.parametrize("api_key", [None, ""])
def test_daily_without_api_key_skips(edinet_db, edinet_env, api_key):
    module = _require_edinet_module()
    _seed_progress(edinet_db, date(2026, 6, 25))
    summary = _run_daily(module, edinet_env, api_key=api_key)
    assert summary["status"] == "skipped"
    assert "EDINET_API_KEY" in summary["reason"]
    assert edinet_env.http.requests == []
    assert _progress(edinet_db) == date(2026, 6, 25)
    skipped = _events(edinet_env, "edinet_index.skipped")
    assert skipped and "EDINET_API_KEY" in skipped[0]["attributes"]["reason"]


def test_daily_fetches_from_last_date_inclusive_and_stores(
        edinet_db, edinet_env):
    module = _require_edinet_module()
    _seed_progress(edinet_db, date(2026, 6, 24))
    edinet_env.http.responses["2026-06-25"] = _FakeResponse(
        payload=_payload([_doc(), _doc("S100TEST3", docTypeCode="160",
                                       secCode="130A0")]))
    edinet_env.http.responses["2026-06-26"] = _FakeResponse(
        payload=_payload([_doc("S100TEST2", docTypeCode="130",
                               parentDocID="S100TEST1")]))
    summary = _run_daily(module, edinet_env, interval_seconds=0.5)
    assert summary["status"] == "ok"
    assert summary["fetched_days"] == 3
    assert summary["stored_documents"] == 3
    assert summary["from_date"] == date(2026, 6, 24)
    assert summary["to_date"] == TODAY
    assert summary["reason"] is None
    # 前回取得日を含めて当日まで、日付順に取得する。
    assert edinet_env.http.requested_dates() == [
        "2026-06-24", "2026-06-25", "2026-06-26"]
    for request in edinet_env.http.requests:
        assert request["url"].startswith(DOCUMENTS_URL)
        assert request["params"]["type"] == "2"
        assert request["params"]["Subscription-Key"] == TEST_KEY
    # 間隔はリクエストの間だけ（最後の後には空けない）。
    assert edinet_env.sleeps == [0.5, 0.5]
    rows = _documents(edinet_db)
    assert [r["doc_id"] for r in rows] == [
        "S100TEST1", "S100TEST2", "S100TEST3"]
    assert rows[0]["stock_code"] == "9999"
    assert rows[0]["sec_code"] == "99990"
    assert rows[0]["period_start"] == date(2025, 4, 1)
    assert rows[0]["csv_flag"] is True
    assert rows[1]["parent_doc_id"] == "S100TEST1"
    assert rows[2]["stock_code"] == "130A"
    assert _progress(edinet_db) == TODAY
    started = _events(edinet_env, "edinet_index.started")
    finished = _events(edinet_env, "edinet_index.finished")
    assert started[0]["attributes"]["kind"] == "daily"
    assert started[0]["attributes"]["from_date"] == "2026-06-24"
    assert started[0]["attributes"]["to_date"] == "2026-06-26"
    assert finished[0]["attributes"]["fetched_days"] == 3
    assert finished[0]["attributes"]["stored_documents"] == 3
    _assert_no_key_leak(edinet_env, summary)


def test_daily_default_interval_is_one_second(edinet_db, edinet_env):
    module = _require_edinet_module()
    _seed_progress(edinet_db, date(2026, 6, 25))
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "ok"
    assert edinet_env.sleeps == [1.0]


def test_daily_api_key_from_environment(edinet_db, edinet_env, monkeypatch):
    module = _require_edinet_module()
    _seed_progress(edinet_db, TODAY)
    monkeypatch.setenv("EDINET_API_KEY", TEST_KEY)
    summary = _run_daily(module, edinet_env, api_key=None)
    assert summary["status"] == "ok"
    assert edinet_env.http.requests[0]["params"]["Subscription-Key"] \
        == TEST_KEY


def test_daily_rerun_same_day_is_idempotent_and_updates(
        edinet_db, edinet_env):
    module = _require_edinet_module()
    _seed_progress(edinet_db, date(2026, 6, 25))
    edinet_env.http.responses["2026-06-26"] = _FakeResponse(
        payload=_payload([_doc()]))
    assert _run_daily(module, edinet_env)["status"] == "ok"
    # 同日再実行は当日分だけを再取得し、内容の変化は更新する。
    edinet_env.http.requests.clear()
    edinet_env.http.responses["2026-06-26"] = _FakeResponse(
        payload=_payload([_doc(filerName="テスト自動車ホールディングス",
                               legalStatus="1")]))
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "ok"
    assert edinet_env.http.requested_dates() == ["2026-06-26"]
    rows = _documents(edinet_db)
    assert len(rows) == 1
    assert rows[0]["filer_name"] == "テスト自動車ホールディングス"
    assert rows[0]["legal_status"] == "1"
    assert _progress(edinet_db) == TODAY


def test_daily_http_429_stops_without_advancing_progress(
        edinet_db, edinet_env):
    module = _require_edinet_module()
    _seed_progress(edinet_db, date(2026, 6, 24))
    edinet_env.http.responses["2026-06-25"] = _FakeResponse(
        status_code=429, text="Too Many Requests")
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "failed"
    assert "429" in summary["reason"]
    # 失敗した日で止まり、その先は取得しない。進捗は前日まで。
    assert edinet_env.http.requested_dates() == [
        "2026-06-24", "2026-06-25"]
    assert _progress(edinet_db) == date(2026, 6, 24)
    failed = _events(edinet_env, "edinet_index.failed")
    assert failed and failed[0]["severity"] == "ERROR"
    assert failed[0]["attributes"]["kind"] == "daily"
    assert failed[0]["attributes"]["date"] == "2026-06-25"
    assert "429" in failed[0]["attributes"]["reason"]
    _assert_no_key_leak(edinet_env, summary)
    # 次回実行で失敗した日から再試行して完了できる。
    edinet_env.http.responses["2026-06-25"] = _FakeResponse(
        payload=_payload([_doc()]))
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "ok"
    assert _progress(edinet_db) == TODAY
    assert len(_documents(edinet_db)) == 1


@pytest.mark.parametrize("outcome", [
    _FakeResponse(status_code=500, text="Internal Server Error"),
    _FakeResponse(payload=_payload([], status="401",
                                   message="APIキーが不正です")),
    _FakeResponse(text="<html>not json</html>"),
    _FakeResponse(payload={"metadata": {"status": "200"}}),
])
def test_daily_fetch_failure_keeps_progress(edinet_db, edinet_env, outcome):
    module = _require_edinet_module()
    _seed_progress(edinet_db, date(2026, 6, 25))
    edinet_env.http.responses["2026-06-26"] = outcome
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "failed"
    assert summary["reason"]
    assert _progress(edinet_db) == date(2026, 6, 25)
    failed = _events(edinet_env, "edinet_index.failed")
    assert failed and failed[0]["attributes"]["reason"]
    _assert_no_key_leak(edinet_env, summary)


def test_daily_connection_error_reason_hides_key(edinet_db, edinet_env):
    module = _require_edinet_module()
    _seed_progress(edinet_db, TODAY)
    # httpx例外の文字列にはクエリ付きURL（キー含む）が入り得る。
    edinet_env.http.responses["2026-06-26"] = httpx.ConnectError(
        "failed: https://api.edinet-fsa.go.jp/api/v2/documents.json"
        f"?date=2026-06-26&type=2&Subscription-Key={TEST_KEY}")
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "failed"
    assert summary["reason"]
    assert _progress(edinet_db) == TODAY
    _assert_no_key_leak(edinet_env, summary)


def test_daily_skips_when_another_sync_holds_lock(edinet_db, edinet_env):
    module = _require_edinet_module()
    _seed_progress(edinet_db, TODAY)
    with _db_factory() as holder:
        locked = holder.execute(
            "SELECT pg_try_advisory_lock(%s) AS locked",
            (ADVISORY_LOCK_KEY,)).fetchone()["locked"]
        assert locked
        try:
            summary = _run_daily(module, edinet_env)
        finally:
            holder.execute(
                "SELECT pg_advisory_unlock(%s)",
                (ADVISORY_LOCK_KEY,))
            holder.commit()
    assert summary["status"] == "skipped"
    assert summary["reason"]
    assert edinet_env.http.requests == []


# ------------------------------------------------------------- 検索


def test_search_by_stock_code_and_doc_type(edinet_db, edinet_env):
    module = _require_edinet_module()
    _seed_progress(edinet_db, TODAY)
    edinet_env.http.responses["2026-06-26"] = _FakeResponse(payload=_payload([
        _doc(),
        _doc("S100TEST2", docTypeCode="130", parentDocID="S100TEST1",
             submitDateTime="2026-06-26 10:30"),
        _doc("S100TEST3", docTypeCode="160", secCode="130A0",
             submitDateTime="2026-06-26 09:00"),
        _doc("S100TEST4", docTypeCode="180", secCode=None),
    ]))
    assert _run_daily(module, edinet_env)["status"] == "ok"
    # 銘柄コード4桁で検索でき、提出日時の降順（訂正が先）。
    rows = module.search_edinet_documents(edinet_db, "9999")
    assert [r["doc_id"] for r in rows] == ["S100TEST2", "S100TEST1"]
    assert rows[0]["parent_doc_id"] == "S100TEST1"
    assert rows[0]["stock_code"] == "9999"
    # 種別で絞れる（有報・半期／訂正優先はPR2がここから組む）。
    rows = module.search_edinet_documents(
        edinet_db, "9999", doc_type_codes=["120"])
    assert [r["doc_id"] for r in rows] == ["S100TEST1"]
    # 英数字コードは小文字でも、5桁形式でも引ける。
    assert [r["doc_id"] for r in module.search_edinet_documents(
        edinet_db, "130a")] == ["S100TEST3"]
    assert [r["doc_id"] for r in module.search_edinet_documents(
        edinet_db, "130A0")] == ["S100TEST3"]
    # secCode無しの書類は銘柄検索には出ないが、蓄積はされている。
    assert module.search_edinet_documents(edinet_db, "8888") == []
    assert len(_documents(edinet_db)) == 4


# ------------------------------------------------------------- 初期構築


def test_build_scans_ten_years(edinet_db, edinet_env):
    module = _require_edinet_module()
    summary = _run_build(module, edinet_env, interval_seconds=0)
    assert summary["status"] == "ok"
    start = date(2016, 6, 26)
    assert summary["from_date"] == start
    assert summary["to_date"] == TODAY
    assert summary["fetched_days"] == (TODAY - start).days + 1
    dates = edinet_env.http.requested_dates()
    assert dates[0] == "2016-06-26"
    assert dates[-1] == "2026-06-26"
    assert len(dates) == (TODAY - start).days + 1
    assert _progress(edinet_db) == TODAY
    started = _events(edinet_env, "edinet_index.started")
    assert started[0]["attributes"]["kind"] == "initial"


def test_build_start_date_on_leap_day(edinet_db, edinet_env):
    module = _require_edinet_module()
    summary = _run_build(module, edinet_env, today=date(2024, 2, 29),
                         interval_seconds=0)
    assert summary["status"] == "ok"
    assert summary["from_date"] == date(2014, 2, 28)
    assert edinet_env.http.requested_dates()[0] == "2014-02-28"


def test_build_resumes_from_progress(edinet_db, edinet_env):
    module = _require_edinet_module()
    # 中断した初期構築の続き：進捗日を含めて再開する。
    _seed_progress(edinet_db, date(2026, 6, 24))
    summary = _run_build(module, edinet_env)
    assert summary["status"] == "ok"
    assert edinet_env.http.requested_dates() == [
        "2026-06-24", "2026-06-25", "2026-06-26"]
    assert _progress(edinet_db) == TODAY


def test_build_failure_keeps_progress_for_resume(edinet_db, edinet_env):
    module = _require_edinet_module()
    _seed_progress(edinet_db, date(2026, 6, 24))
    edinet_env.http.responses["2026-06-25"] = _FakeResponse(
        status_code=503, text="Service Unavailable")
    summary = _run_build(module, edinet_env)
    assert summary["status"] == "failed"
    assert "503" in summary["reason"]
    assert _progress(edinet_db) == date(2026, 6, 24)
    failed = _events(edinet_env, "edinet_index.failed")
    assert failed[0]["attributes"]["kind"] == "initial"


def test_build_without_api_key_skips(edinet_db, edinet_env):
    module = _require_edinet_module()
    summary = _run_build(module, edinet_env, api_key=None)
    assert summary["status"] == "skipped"
    assert "EDINET_API_KEY" in summary["reason"]
    assert edinet_env.http.requests == []


# ------------------------------------------------------------- モジュール実行


def _freeze_edinet_today(monkeypatch, module, moment):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return moment.replace(tzinfo=None)
            return moment.astimezone(tz)

    monkeypatch.setattr(module, "datetime", FrozenDateTime)


def test_main_build_subcommand(edinet_db, edinet_env, monkeypatch, capsys):
    module = _require_edinet_module()
    from app.config import JST
    _seed_progress(edinet_db, date(2026, 6, 25))
    _freeze_edinet_today(
        monkeypatch, module, datetime(2026, 6, 26, 12, 0, tzinfo=JST))
    monkeypatch.setenv("EDINET_API_KEY", TEST_KEY)
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", _analysis_test_db_url())
    edinet_env.http.responses["2026-06-26"] = _FakeResponse(
        payload=_payload([_doc()]))

    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    assert module.main(["build", "--interval-seconds", "0"]) == 0
    assert edinet_env.http.requested_dates() == [
        "2026-06-25", "2026-06-26"]
    assert len(_documents(edinet_db)) == 1
    captured = capsys.readouterr()
    _assert_no_key_leak(edinet_env, captured.out, captured.err)


def test_main_sync_daily_without_api_key_returns_nonzero(
        edinet_db, edinet_env, monkeypatch, capsys):
    module = _require_edinet_module()
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", _analysis_test_db_url())
    assert module.main(["sync-daily"]) == 1
    assert edinet_env.http.requests == []
    captured = capsys.readouterr()
    assert "EDINET_API_KEY" in captured.out + captured.err


def test_main_without_analysis_db_url_returns_nonzero(
        edinet_db, edinet_env, monkeypatch, capsys):
    module = _require_edinet_module()
    monkeypatch.setenv("EDINET_API_KEY", TEST_KEY)
    # ANALYSIS_DATABASE_URL は edinet_env が消している。
    assert module.main(["build"]) == 1
    assert edinet_env.http.requests == []
    captured = capsys.readouterr()
    assert "ANALYSIS_DATABASE_URL" in captured.out + captured.err


def test_daily_without_analysis_db_url_skips(edinet_env):
    module = _require_edinet_module()
    summary = asyncio.run(module.sync_edinet_index_daily(
        api_key=TEST_KEY, today=TODAY, sleep=edinet_env.sleep))
    assert summary["status"] == "skipped"
    assert "ANALYSIS_DATABASE_URL" in summary["reason"]
    assert edinet_env.http.requests == []


# ------------------------------------------------------------- 常駐サービス


def test_next_daily_sync_at():
    from app.config import JST
    assert next_daily_sync_at(
        datetime(2026, 6, 26, 0, 30, tzinfo=JST)) == datetime(
            2026, 6, 26, 1, 0, tzinfo=JST)
    assert next_daily_sync_at(
        datetime(2026, 6, 26, 1, 0, tzinfo=JST)) == datetime(
            2026, 6, 27, 1, 0, tzinfo=JST)
    assert next_daily_sync_at(
        datetime(2026, 6, 26, 23, 59, tzinfo=JST)) == datetime(
            2026, 6, 27, 1, 0, tzinfo=JST)


def _serve_harness(module, edinet_env, start):
    """now_fn と sleep を連動させた常駐ループの実行環境。"""
    from datetime import timedelta
    state = {"now": start}

    async def fake_sleep(seconds):
        edinet_env.sleeps.append(seconds)
        state["now"] += timedelta(seconds=seconds)

    def run(**kwargs):
        kwargs.setdefault("db", _db_factory)
        kwargs.setdefault("api_key", TEST_KEY)
        kwargs.setdefault("interval_seconds", 0)
        kwargs.setdefault("sleep", fake_sleep)
        kwargs.setdefault("now_fn", lambda: state["now"])
        kwargs.setdefault("max_cycles", 1)
        return asyncio.run(module.serve(**kwargs))

    return run


def test_serve_builds_on_start_then_syncs_daily(
        edinet_db, edinet_env):
    module = _require_edinet_module()
    from app.config import JST
    # 中断した初期構築の続きから再開し、翌01:00に日次差分が走る。
    _seed_progress(edinet_db, date(2026, 6, 24))
    run = _serve_harness(
        module, edinet_env, datetime(2026, 6, 26, 0, 30, tzinfo=JST))
    run()
    assert edinet_env.http.requested_dates() == [
        "2026-06-24", "2026-06-25", "2026-06-26",   # 起動時の再開
        "2026-06-26", "2026-06-27",                 # 翌01:00の日次差分
    ]
    # 01:00までの待ち（24.5時間）が入る。
    assert max(edinet_env.sleeps) == 24.5 * 3600
    assert _progress(edinet_db) == date(2026, 6, 27)
    kinds = [e["attributes"]["kind"]
             for e in _events(edinet_env, "edinet_index.started")]
    assert kinds == ["initial", "daily"]


def test_serve_survives_daily_failure(edinet_db, edinet_env):
    module = _require_edinet_module()
    from app.config import JST
    _seed_progress(edinet_db, date(2026, 6, 26))
    edinet_env.http.responses["2026-06-27"] = _FakeResponse(
        status_code=429, text="Too Many Requests")
    run = _serve_harness(
        module, edinet_env, datetime(2026, 6, 26, 12, 0, tzinfo=JST))
    run()  # 失敗しても常駐ループは落ちない
    assert _progress(edinet_db) == date(2026, 6, 26)
    failed = _events(edinet_env, "edinet_index.failed")
    assert failed and "429" in failed[0]["attributes"]["reason"]


def test_serve_without_api_key_stays_up_and_skips(
        edinet_db, edinet_env):
    module = _require_edinet_module()
    from app.config import JST
    run = _serve_harness(
        module, edinet_env, datetime(2026, 6, 26, 12, 0, tzinfo=JST))
    run(api_key=None)
    assert edinet_env.http.requests == []
    skipped = _events(edinet_env, "edinet_index.skipped")
    assert len(skipped) >= 2  # 起動時と日次差分の両方
    assert all("EDINET_API_KEY" in e["attributes"]["reason"]
               for e in skipped)


# ------------------------------------------------------------- 本体との分離


def test_nightly_batch_does_not_sync_edinet(
        db, edinet_db, edinet_env, monkeypatch):
    """日次差分は解析サービスの仕事。本体の夜間バッチ・手動取得では
    EDINETを取得しない（キーが環境にあっても）。"""
    _require_edinet_module()
    from app import main
    from test_fetch import make_fake_client

    freeze_fetch_time(monkeypatch)

    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    main._fetch_lock = asyncio.Lock()
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    _seed_progress(edinet_db, date(2026, 11, 24))
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', '特定', 800, 100)")
    db.commit()
    monkeypatch.setenv("EDINET_API_KEY", TEST_KEY)
    asyncio.run(main.fetch_all("batch"))
    asyncio.run(main.fetch_all("manual"))
    assert edinet_env.http.requests == []
    assert _progress(edinet_db) == date(2026, 11, 24)
    runs = db.execute(
        "SELECT count(*) AS n FROM fetch_runs"
        " WHERE finished_at IS NOT NULL").fetchone()
    assert runs["n"] == 2


# ------------------------------------------------------------- web側の読み取り経路


def test_search_from_env_ok(edinet_db, edinet_env, monkeypatch):
    module = _require_edinet_module()
    _seed_progress(edinet_db, TODAY)
    edinet_env.http.responses["2026-06-26"] = _FakeResponse(
        payload=_payload([_doc()]))
    assert _run_daily(module, edinet_env)["status"] == "ok"
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", _analysis_test_db_url())
    result = module.search_edinet_documents_from_env("9999")
    assert result["status"] == "ok"
    assert [d["doc_id"] for d in result["documents"]] == ["S100TEST1"]


def test_search_from_env_unset_is_unavailable(edinet_env):
    module = _require_edinet_module()
    result = module.search_edinet_documents_from_env("9999")
    assert result["status"] == "unavailable"
    assert "ANALYSIS_DATABASE_URL" in result["reason"]
    assert result["documents"] == []


def test_search_from_env_unreachable_is_unavailable(
        edinet_env, monkeypatch):
    module = _require_edinet_module()
    monkeypatch.setenv(
        "ANALYSIS_DATABASE_URL",
        "postgresql://stock:secret-password@127.0.0.1:1/stock_analysis")
    result = module.search_edinet_documents_from_env("9999")
    assert result["status"] == "unavailable"
    assert result["reason"]
    assert result["documents"] == []
    # 理由に接続URL・パスワードを含めない。
    assert "secret-password" not in result["reason"]
    assert "postgresql://" not in result["reason"]


def test_search_from_env_without_tables_is_unavailable(
        edinet_db, edinet_env, monkeypatch):
    module = _require_edinet_module()
    # 解析用DBはあるがサービス未実行でテーブルが無い状態。
    edinet_db.execute("DROP TABLE IF EXISTS edinet_documents")
    edinet_db.execute("DROP TABLE IF EXISTS edinet_index_progress")
    edinet_db.commit()
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", _analysis_test_db_url())
    result = module.search_edinet_documents_from_env("9999")
    assert result["status"] == "unavailable"
    assert result["reason"]
    assert result["documents"] == []


# ------------------------------------------------------------- スキーマ（サービス側管理）


def test_ensure_schema_creates_tables_idempotently(edinet_db):
    module = _require_edinet_module()
    edinet_db.execute("DROP TABLE IF EXISTS edinet_documents")
    edinet_db.execute("DROP TABLE IF EXISTS edinet_index_progress")
    edinet_db.commit()
    module.ensure_schema(edinet_db)
    edinet_db.commit()
    _seed_progress(edinet_db, TODAY)
    module.ensure_schema(edinet_db)  # 2回目も壊れず、データも残る
    edinet_db.commit()
    assert _progress(edinet_db) == TODAY
    columns = {}
    for row in edinet_db.execute(
            "SELECT table_name, column_name"
            " FROM information_schema.columns"
            " WHERE table_schema = 'public'"
            " AND table_name LIKE 'edinet_%'").fetchall():
        columns.setdefault(row["table_name"], set()).add(row["column_name"])
    assert {
        "doc_id", "edinet_code", "sec_code", "stock_code",
        "doc_type_code", "period_start", "period_end", "submit_datetime",
        "filer_name", "doc_description", "parent_doc_id", "csv_flag",
        "xbrl_flag", "legal_status", "withdrawal_status",
    } <= columns.get("edinet_documents", set())
    assert {"id", "last_fetched_date", "updated_at"} <= columns.get(
        "edinet_index_progress", set())
    pks = {
        (row["table_name"], row["column_name"])
        for row in edinet_db.execute(
            "SELECT tc.table_name, kcu.column_name"
            " FROM information_schema.table_constraints tc"
            " JOIN information_schema.key_column_usage kcu"
            " ON tc.constraint_name = kcu.constraint_name"
            " WHERE tc.constraint_type = 'PRIMARY KEY'"
            " AND tc.table_name LIKE 'edinet_%'").fetchall()
    }
    assert ("edinet_documents", "doc_id") in pks
    assert ("edinet_index_progress", "id") in pks
    indexes = " ".join(
        row["indexdef"] for row in edinet_db.execute(
            "SELECT indexdef FROM pg_indexes"
            " WHERE tablename = 'edinet_documents'").fetchall())
    assert "stock_code" in indexes


def test_sync_creates_schema_on_fresh_analysis_db(edinet_db, edinet_env):
    module = _require_edinet_module()
    edinet_db.execute("DROP TABLE IF EXISTS edinet_documents")
    edinet_db.execute("DROP TABLE IF EXISTS edinet_index_progress")
    edinet_db.commit()
    summary = _run_daily(module, edinet_env)
    # 進捗が無いのでスキップだが、スキーマは作られている。
    assert summary["status"] == "skipped"
    tables = {
        row["table_name"] for row in edinet_db.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'"
            " AND table_name LIKE 'edinet_%'").fetchall()
    }
    assert tables == {"edinet_documents", "edinet_index_progress",
                      "edinet_financial_series",
                      "edinet_financial_extractions",
                      "edinet_financial_jobs",
                      "edinet_qualitative_history",
                      "edinet_issuer_document_targets",
                      "edinet_issuer_documents",
                      "edinet_issuer_document_rows",
                      "edinet_document_list_backfill"}


def test_main_database_and_migrations_have_no_edinet(db):
    """解析用DBのスキーマは本体Alembicに入れない。"""
    _require_edinet_module()
    tables = {
        row["table_name"] for row in db.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'"
            " AND table_name LIKE 'edinet_%'").fetchall()
    }
    assert tables == set()
    migration_files = [
        p.name for p in (WEB_DIR / "migrations" / "versions").glob("*.py")
        if "edinet" in p.name]
    assert migration_files == []


# ------------------------------------------------------------- compose／ADR


def _compose_service_section(name):
    text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    lines = text.splitlines()
    section = []
    inside = False
    for line in lines:
        if line == f"  {name}:":
            inside = True
            continue
        if inside:
            if line and not line.startswith("    "):
                break
            section.append(line)
    return "\n".join(section)


def test_compose_edinet_index_service():
    section = _compose_service_section("analysis-index")
    assert section, "docker-compose.yml に analysis-index サービスがありません"
    # web と同じイメージで、常駐コマンドで切り替える。
    # build の短縮形・context 指定のどちらでも、ビルド対象が
    # ./web（web と同じイメージ）であることを確認する。
    assert "build: ./web" in section or "context: ./web" in section
    assert "app.analysis_index" in section
    assert "serve" in section
    # キーと解析用DB接続はサービス側に渡す。
    assert "EDINET_API_KEY" in section
    assert "ANALYSIS_DATABASE_URL" in section
    assert "stock_analysis" in section
    # 既存サイドカーの型：上限・再起動・ポート非公開。
    assert "mem_limit" in section
    assert "cpus" in section
    assert "restart: unless-stopped" in section
    assert "ports:" not in section
    assert "depends_on" in section


def test_compose_web_has_no_api_key():
    section = _compose_service_section("web")
    assert section
    # web は解析用DBの読み取り接続だけを持ち、キーは持たない。
    assert "ANALYSIS_DATABASE_URL" in section
    assert "stock_analysis" in section
    assert "EDINET_API_KEY" not in section


def test_env_example_has_empty_api_key():
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    lines = [line.strip() for line in env_example.splitlines()
             if line.strip().startswith("EDINET_API_KEY")]
    assert lines == ["EDINET_API_KEY="], lines


def test_adr_records_analysis_service_decision():
    adr_dir = REPO_ROOT / "docs" / "adr"
    candidates = sorted(adr_dir.glob("011-*.md"))
    assert candidates, "docs/adr/011-*.md がありません"
    text = candidates[0].read_text(encoding="utf-8")
    assert "status: Accepted" in text
    for keyword in ("EDINET", "解析用", "postgres_fdw", "銘柄コード"):
        assert keyword in text, f"ADRに「{keyword}」の記載がありません"
    readme = (adr_dir / "README.md").read_text(encoding="utf-8")
    assert candidates[0].name in readme


# ------------------------------------------------- レビュー要対応の回帰防止


def test_edinet_index_imports_without_main_database_url():
    """compose の analysis-index の環境変数だけで import できること。

    本体DBの DATABASE_URL は解析サービスへ渡さない（分離の趣旨）。
    """
    _require_edinet_module()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "EDINET_API_KEY": TEST_KEY,
        "ANALYSIS_DATABASE_URL":
            "postgresql://stock:dummy@127.0.0.1:1/stock_analysis",
    }
    result = subprocess.run(
        [sys.executable, "-c", "import app.edinet_index; print('ok')"],
        cwd=WEB_DIR, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
    assert TEST_KEY not in result.stdout + result.stderr


def test_serve_retries_initial_build_when_no_progress(
        edinet_db, edinet_env):
    """初期構築が進捗なしで失敗しても、翌周期に初期構築を再試行する。"""
    module = _require_edinet_module()
    from app.config import JST
    # 初期構築の初日だけ一時的に失敗し、進捗は1日も進まない。
    edinet_env.http.responses["2016-06-26"] = _FakeResponse(
        status_code=500, text="Internal Server Error")
    run = _serve_harness(
        module, edinet_env, datetime(2026, 6, 26, 12, 0, tzinfo=JST))
    run(max_cycles=1)
    dates = edinet_env.http.requested_dates()
    # 翌周期で初期構築を再試行し、当日まで完了する（開始日は
    # 再試行日の10年前にずれる）。
    assert dates[0] == "2016-06-26"
    assert dates[1] == "2016-06-27"
    assert dates[-1] == "2026-06-27"
    assert _progress(edinet_db) == date(2026, 6, 27)
    kinds = [e["attributes"]["kind"]
             for e in _events(edinet_env, "edinet_index.started")]
    assert kinds == ["initial", "initial"]
    assert _events(edinet_env, "edinet_index.skipped") == []


def test_build_unreachable_analysis_db_returns_failed(
        edinet_env, monkeypatch):
    """解析用DBへ接続できなくても例外を投げず、失敗として記録する。"""
    module = _require_edinet_module()
    monkeypatch.setenv(
        "ANALYSIS_DATABASE_URL",
        "postgresql://stock:secret-password@127.0.0.1:1/stock_analysis")
    summary = asyncio.run(module.build_edinet_index(
        api_key=TEST_KEY, today=TODAY, interval_seconds=0,
        sleep=edinet_env.sleep))
    assert summary["status"] == "failed"
    assert summary["fetched_days"] == 0
    assert summary["reason"]
    assert "secret-password" not in summary["reason"]
    assert "postgresql://" not in summary["reason"]
    failed = _events(edinet_env, "edinet_index.failed")
    assert failed and failed[0]["severity"] == "ERROR"
    assert failed[0]["attributes"]["kind"] == "initial"
    assert failed[0]["attributes"]["reason"] == summary["reason"]
    assert "secret-password" not in str(failed)
    _assert_no_key_leak(edinet_env, summary)


def test_daily_store_failure_returns_failed_and_keeps_progress(
        edinet_db, edinet_env):
    """蓄積中のDBエラーも例外を投げず、進捗を進めずに失敗として返す。"""
    module = _require_edinet_module()
    _seed_progress(edinet_db, date(2026, 6, 25))
    # 型不正な書類（提出者名がDBへ渡せない型）で蓄積時にエラーになる。
    edinet_env.http.responses["2026-06-26"] = _FakeResponse(
        payload=_payload([_doc(filerName=object())]), text="{}")
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "failed"
    assert summary["reason"]
    assert _progress(edinet_db) == date(2026, 6, 25)
    assert _documents(edinet_db) == []
    failed = _events(edinet_env, "edinet_index.failed")
    assert failed and failed[0]["severity"] == "ERROR"
    assert failed[0]["attributes"]["kind"] == "daily"
    assert failed[0]["attributes"]["date"] == "2026-06-26"
    _assert_no_key_leak(edinet_env, summary)
    # ロックが残らず、次回実行で再試行して完了できる。
    edinet_env.http.responses["2026-06-26"] = _FakeResponse(
        payload=_payload([_doc()]))
    summary = _run_daily(module, edinet_env)
    assert summary["status"] == "ok"
    assert _progress(edinet_db) == TODAY
    assert len(_documents(edinet_db)) == 1


def test_serve_survives_analysis_db_failure(edinet_env):
    """解析用DBへ接続できない周期が続いても常駐ループは落ちない。"""
    module = _require_edinet_module()
    from app.config import JST

    def failing_factory():
        raise RuntimeError(
            "connection failed: postgresql://stock:secret-password"
            "@127.0.0.1:1/stock_analysis")

    run = _serve_harness(
        module, edinet_env, datetime(2026, 6, 26, 12, 0, tzinfo=JST))
    run(db=failing_factory, max_cycles=2)
    failed = _events(edinet_env, "edinet_index.failed")
    # 起動時の初期構築と翌2周期の再試行が失敗として記録される。
    assert len(failed) == 3
    assert all(e["severity"] == "ERROR" for e in failed)
    assert "secret-password" not in str(edinet_env.events)
    assert "postgresql://" not in str(edinet_env.events)
    _assert_no_key_leak(edinet_env)
