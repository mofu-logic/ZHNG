"""Issue #502: 日経平均の表示・取得を削除する契約。

合意済み仕様（Issue #502 コメント、2026-12-18 ろじさん決定）:

1. サマリー画面の日経平均の節を削除する。N225 行が DB に残って
   いても表示しない（マイグレーションで消えるが二重に安全）。
2. 夜間バッチ／手動更新で Yahoo!ファイナンス日本から日経平均を
   取得しない。fetch_all は J-Quants 蓄積分の反映だけを行い、
   Yahoo への HTTP リクエストをせず、N225 スナップショットを
   作らない。
3. web/app/yahoo.py は削除する。UA は他取引所日報PDF・祝日CSV
   取得で共用されているため、適切な場所へ移して共用を維持する
   （定数名・置き場は実装担当が決めてよい。ここでは yahoo
   モジュールが存在しないことと、既存取得経路が同じ UA で
   壊れずに動くことを固定する）。
4. 手動更新ボタン文言は「J-Quantsの配当予想と銘柄情報を今すぐ
   更新」。データ更新画面・設定画面の説明文から日経平均取得を
   除き、J-Quants 反映だけであることを正確に書く。
5. 市場が開いている時間帯の開始拒否は日経平均の途中値対策
   だったため廃止する。取引時間中でも手動更新／バッチ反映を
   開始できる。
6. 既存 daily_snapshots の N225 行はマイグレーション（0026）で
   削除する。downgrade で復元できない旨をマイグレーションの
   docstring に書く。
7. 文書（data-sources・画面仕様・運用手順書・データ辞書・
   README・ARCHITECTURE・AGENTS・run-tests スキル）を実態に
   合わせ、新規 ADR 023 で ADR 021 Decision 4 の日経平均取得・
   開始拒否部分と「決定しないこと」の日経平均項目、ADR 022 の
   同項目を置き換える（既存 ADR 本文は書き換えない）。
8. AI相談 Web 取得拒否リストの Yahoo!ファイナンス遮断と、
   銘柄コードの Yahoo 外部リンクは維持する（データ取得では
   ない）。
"""
import asyncio
import importlib.util
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app import fetch_service, main
from app.config import JST
from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    freeze_fetch_time,
    scratch_db_url,
    seed_settings,
    seed_stock_holding,
)
from test_fetch import FakeResponse, _seed_two_stocks
from test_parse import INDEX_PAGE

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"

# 2026-11-25 は水曜日で通常の取引日。
WED = date(2026, 11, 25)

HOLIDAY_CSV = (
    "国民の祝日・休日月日,国民の祝日・休日名称\n"
    "2026/11/23,勤労感謝の日\n"
    "2027/1/1,元日\n"
)


def _at(hour, minute=0):
    return datetime(WED.year, WED.month, WED.day, hour, minute, tzinfo=JST)


class _CsvResponse(FakeResponse):
    def __init__(self, status_code=200, text=""):
        super().__init__(status_code, text)
        self.content = text.encode("shift_jis", errors="replace")


def _make_recording_client(requests):
    """全リクエストを記録するフェイク httpx クライアント。

    祝日CSVには CSV を、それ以外には日経平均ページ相当を返す。
    削除前の実装が Yahoo を取りに行けば、リクエスト記録と
    N225 スナップショットの両方に痕跡が残る。
    """

    class RecordingAsyncClient:
        def __init__(self, headers=None, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            requests.append(url)
            if "cao.go.jp" in url:
                return _CsvResponse(200, HOLIDAY_CSV)
            return FakeResponse(200, INDEX_PAGE)

    return RecordingAsyncClient


@pytest.fixture()
def recording_fetch(monkeypatch):
    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    main._fetch_lock = asyncio.Lock()
    requests = []
    monkeypatch.setattr(
        main.httpx, "AsyncClient", _make_recording_client(requests)
    )
    return requests


def _only_run(db):
    runs = db.execute("SELECT * FROM fetch_runs ORDER BY id").fetchall()
    assert len(runs) == 1
    return runs[0]


def _assert_run_completed(db):
    run = _only_run(db)
    assert run["finished_at"] is not None
    assert run["total_count"] == 2
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0
    # 開始拒否の理由文が記録されていないこと。
    assert "市場が開いている" not in (run["note"] or "")
    return run


def _assert_no_n225_snapshot(db):
    rows = db.execute(
        "SELECT code FROM daily_snapshots WHERE code = 'N225'"
    ).fetchall()
    assert rows == []


# --- 1. サマリー画面の日経平均の節 -------------------------------------


def test_summary_has_no_nikkei_section_even_with_n225_row(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    for snap_date, close, prev_close in [
        (date(2026, 11, 24), 900, 890),
        (date(2026, 11, 25), 1000, 900),
    ]:
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " prev_close) VALUES ('9999', %s, %s, %s)",
            (snap_date, close, prev_close),
        )
    # マイグレーション前など N225 行が残っていても表示しない。
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price, prev_close)"
        " VALUES ('N225', '2026-11-25', 58000, 57000)"
    )
    db.commit()
    r = client.get("/summary")
    assert r.status_code == 200
    assert "<h2>日経平均</h2>" not in r.text
    assert "日経平均" not in r.text
    assert "58,000" not in r.text


def test_summary_has_no_nikkei_section_without_data(client, db):
    r = client.get("/summary")
    assert r.status_code == 200
    assert "日経平均" not in r.text


# --- 2/5. fetch_all は J-Quants 反映だけ・取引時間中も開始できる -------


def test_manual_fetch_during_market_hours_makes_no_http_request(
    db, recording_fetch, monkeypatch
):
    _seed_two_stocks(db)
    freeze_fetch_time(monkeypatch, _at(10, 0))
    asyncio.run(main.fetch_all("manual"))
    _assert_run_completed(db)
    # 手動更新は J-Quants 蓄積分の反映だけなので HTTP 取得は無い。
    assert recording_fetch == []
    _assert_no_n225_snapshot(db)
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots"
    ).fetchone()["c"] == 0


def test_batch_during_market_hours_fetches_no_yahoo(
    db, recording_fetch, monkeypatch
):
    _seed_two_stocks(db)
    freeze_fetch_time(monkeypatch, _at(10, 0))
    asyncio.run(main.fetch_all("batch"))
    _assert_run_completed(db)
    # バッチで許される外部取得は祝日CSVの年次更新だけ。
    assert [u for u in recording_fetch if "yahoo" in u] == []
    assert all("cao.go.jp" in u for u in recording_fetch), recording_fetch
    _assert_no_n225_snapshot(db)


def test_batch_after_close_fetches_no_yahoo_and_writes_no_n225(
    db, recording_fetch, monkeypatch
):
    _seed_two_stocks(db)
    freeze_fetch_time(monkeypatch, _at(20, 0))
    asyncio.run(main.fetch_all("batch"))
    _assert_run_completed(db)
    assert [u for u in recording_fetch if "yahoo" in u] == []
    assert all("cao.go.jp" in u for u in recording_fetch), recording_fetch
    _assert_no_n225_snapshot(db)
    assert db.execute(
        "SELECT count(*) c FROM daily_snapshots"
    ).fetchone()["c"] == 0


# --- 3. yahoo.py の削除と UA の共用維持 ---------------------------------


def test_yahoo_module_is_removed():
    assert importlib.util.find_spec("app.yahoo") is None
    assert not (WEB_DIR / "app" / "yahoo.py").exists()
    assert not hasattr(fetch_service, "_fetch_nikkei")
    assert not hasattr(main, "parse_index_page")


def test_quotation_pdf_fetch_still_sends_user_agent(monkeypatch):
    from app.quotations import service as quotation_service

    seen = {}

    class FakeSyncClient:
        def __init__(self, headers=None, timeout=None, follow_redirects=None):
            seen["headers"] = headers

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url):
            seen["url"] = url

            class Resp:
                status_code = 200
                content = b"%PDF-1.4 fake"

            return Resp()

    monkeypatch.setattr(quotation_service.httpx, "Client", FakeSyncClient)
    content = quotation_service._fetch_pdf("https://example.invalid/x.pdf")
    assert content.startswith(b"%PDF-")
    assert seen["headers"]["User-Agent"]


def test_holiday_csv_and_quotation_pdf_share_user_agent(db, monkeypatch):
    """祝日CSV取得と日報PDF取得が同じ UA を送る（共用の維持）。"""
    from app import trading_calendar
    from app.quotations import service as quotation_service

    pdf_headers = {}

    class FakeSyncClient:
        def __init__(self, headers=None, timeout=None, follow_redirects=None):
            pdf_headers.update(headers or {})

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url):
            class Resp:
                status_code = 200
                content = b"%PDF-1.4 fake"

            return Resp()

    monkeypatch.setattr(quotation_service.httpx, "Client", FakeSyncClient)
    quotation_service._fetch_pdf("https://example.invalid/x.pdf")

    csv_headers = {}

    class FakeAsyncClient:
        def __init__(self, headers=None, timeout=None):
            csv_headers.update(headers or {})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            return _CsvResponse(200, HOLIDAY_CSV)

    monkeypatch.setattr(
        trading_calendar.httpx, "AsyncClient", FakeAsyncClient
    )

    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False

    asyncio.run(
        trading_calendar._refresh_holidays_if_needed(
            lambda: _Ctx(), _at(1, 0)
        )
    )
    # 祝日CSVの取り込み自体も壊れていないこと。
    rows = db.execute(
        "SELECT holiday_date FROM trading_holidays ORDER BY holiday_date"
    ).fetchall()
    assert [r["holiday_date"] for r in rows] == [
        date(2026, 11, 23), date(2027, 1, 1)
    ]
    assert pdf_headers["User-Agent"]
    assert csv_headers["User-Agent"] == pdf_headers["User-Agent"]


# --- 4. ボタン文言と説明文 ----------------------------------------------


def test_data_page_button_and_description_are_jquants_only(client, db):
    seed_settings(db)
    r = client.get("/data")
    assert r.status_code == 200
    assert "J-Quantsの配当予想と銘柄情報を今すぐ更新" in r.text
    assert "日経平均" not in r.text
    assert "J-Quants" in r.text


def test_settings_description_is_jquants_only(client, db):
    seed_settings(db)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "日経平均" not in r.text
    assert "J-Quants反映" in r.text


# --- 6. マイグレーション 0026 -------------------------------------------


def _migration_0026_files():
    return sorted((WEB_DIR / "migrations" / "versions").glob("0026_*.py"))


def test_migration_0026_documents_irreversible_n225_delete():
    files = _migration_0026_files()
    assert len(files) == 1, files
    text = files[0].read_text(encoding="utf-8")
    assert "0025_indicator_disc_dates" in text
    assert "N225" in text
    # downgrade で復元できない旨が docstring 等に書かれていること。
    assert re.search(r"復元でき(ない|ません)|復元不可", text), text


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


def _alembic(db_url, *args):
    env = dict(os.environ, DATABASE_URL=db_url)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c",
         str(WEB_DIR / "alembic.ini"), *args],
        cwd=WEB_DIR, env=env, capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )


@pytest.fixture()
def migration_scratch_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_mig502"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    yield scratch
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def test_migration_0026_deletes_only_n225_snapshots(migration_scratch_db):
    db_url = scratch_db_url(migration_scratch_db)
    _alembic(db_url, "upgrade", "0025_indicator_disc_dates")
    with psycopg.connect(_conninfo(migration_scratch_db)) as conn:
        conn.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES ('N225', '2026-11-25', 58000),"
            " ('N225', '2026-12-17', 59000),"
            " ('9999', '2026-12-17', 1000)"
        )
        conn.commit()
    _alembic(db_url, "upgrade", "head")
    with psycopg.connect(_conninfo(migration_scratch_db)) as conn:
        codes = [
            r[0]
            for r in conn.execute(
                "SELECT code FROM daily_snapshots ORDER BY code"
            ).fetchall()
        ]
    assert codes == ["9999"]
    # downgrade しても削除した N225 行は復元されない（エラーにも
    # ならない）。
    _alembic(db_url, "downgrade", "0025_indicator_disc_dates")
    with psycopg.connect(_conninfo(migration_scratch_db)) as conn:
        codes = [
            r[0]
            for r in conn.execute(
                "SELECT code FROM daily_snapshots ORDER BY code"
            ).fetchall()
        ]
    assert codes == ["9999"]


# --- 7. 文書と ADR 023 ---------------------------------------------------

_DOCS_WITHOUT_NIKKEI = [
    "README.md",
    "ARCHITECTURE.md",
    "AGENTS.md",
    "docs/runbook.md",
    "docs/data-sources.md",
    "docs/data-dictionary.md",
    "docs/screens/summary.md",
    "docs/screens/data-update.md",
    ".agents/skills/run-tests/SKILL.md",
]


@pytest.mark.parametrize("relpath", _DOCS_WITHOUT_NIKKEI)
def test_docs_no_longer_describe_nikkei_fetch(relpath):
    text = (REPO_ROOT / relpath).read_text(encoding="utf-8")
    assert "日経平均" not in text, relpath
    assert "998407" not in text, relpath


def test_data_update_screen_spec_names_the_new_button():
    text = (REPO_ROOT / "docs/screens/data-update.md").read_text(
        encoding="utf-8"
    )
    assert "J-Quantsの配当予想と銘柄情報を今すぐ更新" in text


def test_adr_023_replaces_nikkei_parts_of_adr_021_and_022():
    files = sorted((REPO_ROOT / "docs/adr").glob("023-*.md"))
    assert len(files) == 1, files
    text = files[0].read_text(encoding="utf-8")
    assert "日経平均" in text
    # ADR 021 Decision 4（日経平均取得・開始拒否）と「決定しない
    # こと」の日経平均項目、ADR 022 の同項目の置き換えであること
    # が読み取れること。
    assert re.search(r"ADR[ -]?021", text)
    assert re.search(r"ADR[ -]?022", text)
    assert "開始拒否" in text
    readme = (REPO_ROOT / "docs/adr/README.md").read_text(encoding="utf-8")
    assert "023" in readme
    assert files[0].name in readme


# --- 8. 維持するもの ------------------------------------------------------


def test_ai_web_fetch_still_blocks_yahoo_finance():
    from app.core.ai_web_fetch_blocklist import _blocked_domain

    assert _blocked_domain("finance.yahoo.co.jp") == "finance.yahoo.co.jp"
    assert _blocked_domain("sub.finance.yahoo.co.jp") == (
        "finance.yahoo.co.jp"
    )


def test_stock_code_yahoo_link_is_kept(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price, prev_close)"
        " VALUES ('9999', '2026-11-25', 1000, 900)"
    )
    db.commit()
    r = client.get("/summary")
    assert r.status_code == 200
    assert "https://finance.yahoo.co.jp/quote/9999" in r.text
