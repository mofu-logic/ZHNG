"""Shared fixtures for the stock-app test suite.

Pure-function tests need no database. DB-backed tests use the database
named by TEST_DATABASE_URL (falling back to DATABASE_URL); when no test
database is reachable they are skipped, so the suite still runs anywhere.

Local run (against the dev stack on ubuntu):
    TEST_DATABASE_URL=postgresql://stock:***@localhost:5432/stock_test \
    PYTHONPATH=web pytest tests --cov=app --cov-report=term-missing
"""
import importlib
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "web"))

TEST_DB_URL = os.environ.get("TEST_DATABASE_URL") or os.environ.get(
    "DATABASE_URL", "postgresql://stock:stock@localhost:5432/stock_test"
)
os.environ["DATABASE_URL"] = TEST_DB_URL
# 株式相場表の監視ループは実ネットワークへ出るためテストでは止める
os.environ["QUOTATION_WATCHER_DISABLED"] = "1"
# 夜間バッチのスケジューラも止める（01:00固定で、テスト実行が
# その時刻に重なると実取得へ出るため。Issue #637）
os.environ["SCHEDULER_DISABLED"] = "1"

# The imports below intentionally come after the sys.path and
# DATABASE_URL setup above: app reads DATABASE_URL at import time,
# so they cannot move to the top of the file (E402 is expected here).
import psycopg  # noqa: E402
import pytest  # noqa: E402
from hypothesis import settings as _hypothesis_settings  # noqa: E402
from psycopg.conninfo import (  # noqa: E402
    conninfo_to_dict,
    make_conninfo,
)
from psycopg.rows import dict_row  # noqa: E402

from app import fetch_service, main, stock_resolve  # noqa: E402
from app.routes import holdings as holdings_routes  # noqa: E402
from app.config import JST  # noqa: E402

# Hypothesis profiles (two-tier operation for the property tests in
# tests/test_properties.py):
# - "light" (default, also what CI runs): few examples, derandomized
#   so failures reproduce exactly and the suite stays fast.
# - "heavy": many more examples for pre-release / pre-deploy digging.
# Select with the HYPOTHESIS_PROFILE environment variable.
_hypothesis_settings.register_profile(
    "light", max_examples=25, derandomize=True
)
_hypothesis_settings.register_profile("heavy", max_examples=300)
_hypothesis_settings.load_profile(
    os.environ.get("HYPOTHESIS_PROFILE", "light")
)

# Tests that run fetch_all must not depend on the wall clock
# (holiday refresh and run recording are time-sensitive). Pin
# them to a trading day after the close: Wednesday 2026-11-25
# 20:00 JST (the same date the #137 window tests use).
FROZEN_FETCH_TIME = datetime(2026, 11, 25, 20, 0, tzinfo=JST)


def freeze_fetch_time(monkeypatch, moment=FROZEN_FETCH_TIME):
    """Pin datetime.now() in fetch_service and routes/holdings
    to the given moment."""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return moment.replace(tzinfo=None)
            return moment.astimezone(tz)

    monkeypatch.setattr(fetch_service, "datetime", FrozenDateTime)
    monkeypatch.setattr(holdings_routes, "datetime", FrozenDateTime)


# 投資信託のデータ更新日は投入日（当日）を自動設定する（#655）。
# JST の日付と UTC の日付がずれる 00:30 JST に固定し、JST の
# 今日が入ることを検証できるようにする。
FROZEN_TRUST_TIME = datetime(2026, 12, 23, 0, 30, tzinfo=JST)


def freeze_investment_trust_time(monkeypatch,
                                 moment=FROZEN_TRUST_TIME):
    """Pin the clocks on the investment-trust paths to ``moment``.

    実装がどのモジュールで今日を決めるか（core / routes /
    schemas）に依らないよう、経路上のモジュール群の
    datetime / date をまとめて差し替える。固定した日付の
    ISO 文字列を返す。
    """

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return moment.replace(tzinfo=None)
            return moment.astimezone(tz)

        @classmethod
        def today(cls):
            return moment.replace(tzinfo=None)

    class FrozenDate(date):
        @classmethod
        def today(cls):
            return moment.date()

    for name in ("app.core.investment_trusts",
                 "app.routes.investment_trusts",
                 "app.schemas",
                 "app.config"):
        module = importlib.import_module(name)
        monkeypatch.setattr(module, "datetime", FrozenDateTime,
                            raising=False)
        monkeypatch.setattr(module, "date", FrozenDate,
                            raising=False)
    return moment.date().isoformat()


TABLES = [
    "quotation_master",
    "quotation_imports",
    "csv_import_presets",
    "investment_trust_daily_records",
    "investment_trusts",
    "saved_asset_state_items",
    "saved_asset_states",
    "asset_items",
    "asset_trend_combinations",
    "saved_expense_state_items",
    "saved_expense_states",
    "expense_items",
    "saved_income_state_items",
    "saved_income_states",
    "income_items",
    "app_logs",
    "ai_connections",
    "ai_skills",
    "ai_consultations",
    "ai_ir_check_items",
    "ai_ir_check_runs",
    "ai_benefit_fetch_items",
    "ai_benefit_fetch_runs",
    "ai_ir_list_urls",
    "ir_dividend_forecast_discoveries",
    "ir_dividend_forecast_records",
    "ai_tool_results",
    "ai_request_templates",
    "ai_screening_latest_items",
    "ai_screening_latest_run",
    "ai_screening_request_templates",
    "benefits",
    "stock_judgments",
    "candidates",
    "dividend_changes",
    "daily_snapshots",
    "fetch_runs",
    "sales",
    "buy_lots",
    "holdings",
    "holding_events",
    "stocks",
    "settings",
    "brokers",
    "trading_holidays",
    "trading_calendar_state",
]


def _db_available():
    try:
        with psycopg.connect(TEST_DB_URL, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


DB_AVAILABLE = _db_available()


WEB_DIR = Path(__file__).resolve().parent.parent / "web"
ALEMBIC_INI = WEB_DIR / "alembic.ini"


def scratch_db_url(dbname):
    """TEST_DB_URL と同じ接続先で DB 名だけ差し替えた URL を返す。"""
    parts = conninfo_to_dict(TEST_DB_URL)
    user = parts.get("user") or "stock"
    password = parts.get("password") or ""
    host = parts.get("host") or "localhost"
    port = parts.get("port") or 5432
    auth = quote(str(user))
    if password:
        auth += ":" + quote(str(password))
    return f"postgresql://{auth}@{host}:{port}/{dbname}"


def test_db_url():
    """TEST_DB_URL を URL 形式で返す（conninfo 形式の場合は組み立てる）。"""
    if "://" in TEST_DB_URL:
        return TEST_DB_URL
    dbname = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    return scratch_db_url(dbname)


def scratch_conninfo(dbname):
    """TEST_DB_URL と同じ接続先で DB 名だけ差し替えた conninfo を返す。"""
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


def run_alembic(db_url, *args):
    """指定した DB へ alembic の任意のコマンドを実行する。

    Alembic 設定は web/alembic.ini、env.py は DB URL を
    app.config.DATABASE_URL（環境変数 DATABASE_URL）から取る前提で、
    対象 DB の URL を環境変数で渡してサブプロセスで実行する。
    マイグレーション経路のテスト（特定リビジョンへの upgrade /
    downgrade / stamp など）はこのヘルパーを使うこと。各テスト
    ファイルに実行手順を複写しない。
    """
    env = dict(os.environ)
    env["DATABASE_URL"] = db_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), *args],
        cwd=WEB_DIR, env=env, capture_output=True, text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    return result


def run_alembic_upgrade(db_url):
    """指定した DB へ alembic upgrade head を適用する（Issue #239）。"""
    return run_alembic(db_url, "upgrade", "head")


def _scratch_db(row_factory=None, suffix="_mig_scratch"):
    """まっさらな使い捨てデータベースをテストごとに作り直す。

    DB 名は TEST_DB_URL の DB 名に接尾辞を付けたもの
    （タプル行版 "_mig_scratch"、dict 行版 "_mig_scratch_dict"。
    両フィクスチャを同時に使っても衝突しない）。
    並行作業とぶつからないよう、実行時は専用テスト DB を
    TEST_DATABASE_URL に指定すること（共有 DB を使うと scratch の
    作り直しが他作業と競合する）。
    """
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}{suffix}"
    with psycopg.connect(scratch_conninfo("postgres"),
                         autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    kwargs = {"row_factory": row_factory} if row_factory else {}
    conn = psycopg.connect(scratch_conninfo(scratch), **kwargs)
    yield conn
    conn.close()
    with psycopg.connect(scratch_conninfo("postgres"),
                         autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


@pytest.fixture()
def scratch_db():
    """マイグレーション経路テスト用の使い捨て DB（タプル行）。"""
    yield from _scratch_db()


@pytest.fixture()
def scratch_db_dict():
    """マイグレーション経路テスト用の使い捨て DB（dict 行）。"""
    yield from _scratch_db(dict_row, suffix="_mig_scratch_dict")


@pytest.fixture(scope="session", autouse=True)
def _schema():
    if not DB_AVAILABLE:
        yield
        return
    run_alembic_upgrade(test_db_url())
    yield


@pytest.fixture()
def db():
    """A clean, empty database (schema applied, all tables truncated)."""
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    conn = psycopg.connect(TEST_DB_URL, row_factory=dict_row)
    conn.execute(
        "TRUNCATE " + ", ".join(TABLES) + " RESTART IDENTITY CASCADE"
    )
    # 解析用DBの蓄積テーブル（J-Quants・EDINET書類）はテストでは
    # 同じDBに作られるため、存在すれば併せて空にする（#502）。
    for table in ("jquants_equities_master", "jquants_fins_summary",
                  "jquants_fetch_progress"):
        conn.execute(
            "DO $$ BEGIN IF to_regclass('public." + table + "')"
            " IS NOT NULL THEN TRUNCATE " + table + "; END IF; END $$")
    conn.commit()
    yield conn
    # EDINET蓄積テーブルは解析用DBのもので本体DBには無い。解決
    # テスト（#502）が解析用DBの代わりに同じDBへ作るため、次
    # テストへ漏らさないよう teardown で落とす（必要なテストは
    # 自前で作る）。setup で落とすと、本体マイグレーションが
    # 誤って edinet_* テーブルを作っても境界テスト
    # （test_main_database_and_migrations_have_no_edinet）が
    # 検出できなくなるため、実行前には落とさない。
    conn.rollback()
    conn.execute(
        "DROP TABLE IF EXISTS edinet_documents, edinet_index_progress,"
        " edinet_financial_series, edinet_financial_extractions,"
        " edinet_financial_jobs, edinet_qualitative_history,"
        " edinet_issuer_document_rows, edinet_issuer_documents,"
        " edinet_issuer_document_targets CASCADE")
    conn.commit()
    conn.close()


@pytest.fixture()
def client(db):
    from fastapi.testclient import TestClient

    return TestClient(main.app)


@pytest.fixture(autouse=True)
def _fake_context_values(monkeypatch):
    """相談作成時の文脈への数値追加（Issue #472）を実ネットワーク・
    解析用DBから切り離す。既定は架空値の成功とし、失敗・時間切れを
    確かめるテストは ai_context の取得関数を個別に差し替える。"""
    from app.core import ai_context

    monkeypatch.setattr(
        ai_context, "fetch_latest_jgb_10y_yield",
        lambda: {"reference_date": date(2026, 12, 10),
                 "yield_percent": 1.234,
                 "source_url": "https://www.mof.go.jp/jgbs/reference/"
                               "interest_rate/jgbcm.csv",
                 "fallback": False})
    monkeypatch.setattr(
        ai_context, "fetch_document_index",
        lambda code: {"status": "ok", "stock_code": code,
                      "text": f"銘柄コード {code} の蓄積書類索引"
                              "（テスト用）",
                      "reason": None})
    monkeypatch.setattr(
        ai_context, "fetch_financial_series",
        lambda code, **kwargs: {"status": "ok", "stock_code": code,
                      "text": f"銘柄コード {code} の開示書類の財務系列"
                              "（出典: EDINET、単位: 百万円）",
                      "reason": None})

# ------------------------------------------------- 銘柄解決のテスト用差し替え
# 本番の銘柄解決（app.stock_resolve.resolve_stock_info）はJ-Quants
# 銘柄マスタ＋相場表終値で解決する（#502）。登録系の既存テストは
# 解決結果（市場・銘柄名・価格・指標）だけに依存するため、既定では
# テストが用意したフェイクページ（httpx差し替え）から解決結果を
# 作る差し替えを実体（app.stock_resolve.resolve_stock_info）へ
# 入れる（#601）。実解決を検証するテストは
# use_real_resolve_stock_info で差し替えを実体へ戻してから呼ぶ。
# 差し替え前の実体。フェイクが既存行不完全時に実解決へ委ねる先と、
# 実解決を検証するテストが差し替えを戻す先になる。
_REAL_RESOLVE_STOCK_INFO = stock_resolve.resolve_stock_info


def use_real_resolve_stock_info(monkeypatch):
    """銘柄解決の差し替えを実体に戻す（実解決を検証するテスト用）。"""
    monkeypatch.setattr(
        stock_resolve, "resolve_stock_info", _REAL_RESOLVE_STOCK_INFO)
    return stock_resolve


def _fake_page_fields(html):
    import re as _re
    fields = {}
    for term, dd in _re.findall(
            r'<dt class="_DataListItem__term_[^"]*">(.*?)</dt>\s*'
            r'<dd[^>]*>(.*?)</dd>', html, _re.S):
        name = "".join(_re.findall(
            r'<span class="_DataListItem__(?:name|sub)_[^"]*">'
            r'([^<]*)</span>', term)).strip()
        if not name or name in fields:
            continue
        m = _re.search(
            r'<span class="_StyledNumber__value_[^"]*">'
            r'([\d,\.]+)</span>', dd)
        if m:
            fields[name] = float(m.group(1).replace(",", ""))
        elif name.startswith("PER"):
            m = _re.search(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*倍", dd)
            if m:
                fields[name] = float(m.group(1).replace(",", ""))
    return fields


def _fake_page_price(html):
    import re as _re
    board = _re.search(
        r'class="_CommonPriceBoard__price_[^"]*"(.*?)'
        r'(?:<dl|</body>)', html, _re.S)
    if board:
        scope = board.group(1)
    else:
        board = _re.search(r'class="_PriceBoard[^"]*"(.*)', html, _re.S)
        scope = board.group(1) if board else ""
    m = _re.search(
        r'<span class="_StyledNumber__value_[^"]*">'
        r'([\d,\.]+)</span>', scope)
    return float(m.group(1).replace(",", "")) if m else None


async def _fake_resolve_stock_info(code, *, allow_no_price=False):
    import re as _re

    # 既存stocks行が不完全な場合の解決（#502、レビュー往復1回目で
    # 全入口が解決するようになった）は、実解決をテストDBへ向けて
    # 行う。フェイクページ（Yahoo想定）では既存行の空欄を相場表
    # 由来マスタ等で埋める実態を再現できず、モックの無い既存
    # テストが実ネットワークへ出てしまうため。既存行が完全な
    # 場合と未知コードは従来どおりフェイクページで解決する。
    if DB_AVAILABLE:
        with psycopg.connect(TEST_DB_URL, row_factory=dict_row) as _c:
            _row = _c.execute(
                "SELECT name, market, industry FROM stocks"
                " WHERE code = %s", (code.strip().upper(),)).fetchone()
            _has_master = _c.execute(
                "SELECT to_regclass(%s) AS reg",
                ("public.jquants_equities_master",),
            ).fetchone()["reg"] is not None
        if _row is not None and _has_master \
                and stock_resolve.stock_info_incomplete(_row):
            _orig = (stock_resolve._analysis_db, stock_resolve._main_db)
            stock_resolve._analysis_db = lambda: psycopg.connect(
                TEST_DB_URL, row_factory=dict_row)
            stock_resolve._main_db = lambda: psycopg.connect(
                TEST_DB_URL, row_factory=dict_row)
            try:
                return await _REAL_RESOLVE_STOCK_INFO(
                    code, allow_no_price=allow_no_price)
            finally:
                stock_resolve._analysis_db, stock_resolve._main_db = _orig

    import httpx as _httpx
    last_error = None
    async with _httpx.AsyncClient(timeout=25) as client:
        for suffix, market in (("T", "東証"), ("N", "名証"),
                               ("S", "札証"), ("F", "福証")):
            r = await client.get(
                f"https://finance.yahoo.co.jp/quote/{code}.{suffix}")
            if r.status_code == 404:
                continue
            if r.status_code != 200:
                last_error = RuntimeError(f"HTTP {r.status_code}")
                continue
            price = _fake_page_price(r.text)
            fields = _fake_page_fields(r.text)
            m = _re.search(
                r"<title>(.*?)【" + _re.escape(code) + "】",
                r.text, _re.S)
            name = m.group(1).strip() if m else None
            if price is None and allow_no_price:
                return market, name, None, fields
            if price is None or price <= 0:
                raise RuntimeError("price not found in page")
            return market, name, price, fields
    if last_error is not None:
        raise last_error
    raise RuntimeError("銘柄が見つかりませんでした")


@pytest.fixture(autouse=True)
def _isolate_jgb_yield_cache(monkeypatch, tmp_path):
    """国債利回りのファイル保存キャッシュ（Issue #638）をテストごとに
    隔離する。既定パス（/srv/cache 配下）がテスト実行環境で書ける
    場合に、テスト間で値が漏れて実ネットワーク境界の差し替えを
    素通りしないようにする。"""
    monkeypatch.setenv(
        "JGB_YIELD_CACHE_PATH", str(tmp_path / "jgb-10y-yield.json"))


@pytest.fixture(autouse=True)
def _fake_stock_resolve(monkeypatch):
    monkeypatch.setattr(
        stock_resolve, "resolve_stock_info", _fake_resolve_stock_info)

@pytest.fixture(autouse=True)
def _fake_analysis_db(monkeypatch):
    """夜間バッチのJ-Quants反映（#502）をテストDBへ向ける。

    解析用DBの蓄積テーブルはテストでは本体DBと同じDBに作り、
    db フィクスチャが中身を空にする。蓄積が空でも反映は成功
    （対象は ok）になるため、既存の fetch 系テストは従来どおり
    通る。蓄積内容そのものを確かめるテストは行を入れて使う。
    """
    if not DB_AVAILABLE:
        return
    import psycopg as _psycopg
    from psycopg.rows import dict_row as _dict_row

    from app import fetch_service
    from app.jquants_fins import ensure_jquants_schema
    from app.jquants_master import ensure_master_schema

    conn = _psycopg.connect(TEST_DB_URL, row_factory=_dict_row)
    try:
        ensure_jquants_schema(conn)
        ensure_master_schema(conn)
        conn.commit()
    finally:
        conn.close()

    def factory():
        return _psycopg.connect(TEST_DB_URL, row_factory=_dict_row)

    monkeypatch.setattr(
        fetch_service, "_analysis_db_factory", lambda: factory)


def seed_settings(conn, **overrides):
    values = {
        "tax_rate": "0.20315",
        "target_dividend_total": "1200000",
        "target_monthly_income": "79685",
        "target_yield_buy": "0.03",
        "target_yield_now": "0.035",
        "target_yield_portfolio": "0.04",
    }
    values.update(overrides)
    for k, v in values.items():
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (%s, %s)", (k, v)
        )
    conn.commit()


def seed_stock_holding(
    conn,
    code="9999",
    name="テスト銘柄",
    market="東証",
    avg_price=800,
    shares=100,
    price=1000,
    dividend=40,
    benefit=5000,
):
    conn.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)",
        (code, name, market),
    )
    conn.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', %s, %s)",
        (code, avg_price, shares),
    )
    if price is not None:
        # 現在値は daily_snapshots の最新終値（#441）。シード日付は
        # 古い日に置き、テストが後から入れる新しいスナップショットが
        # 最新として勝つようにする。
        conn.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES (%s, '2026-01-05', %s)"
            " ON CONFLICT (code, snap_date) DO UPDATE SET"
            " close_price = EXCLUDED.close_price",
            (code, price),
        )
    if dividend is not None:
        # 配当予想は日次スナップショット側（最新開示の配当予想の
        # 入口、#577）。優待レコードは下で benefit に応じて置く。
        conn.execute(
            "INSERT INTO daily_snapshots(code, snap_date,"
            " dividend_forecast) VALUES (%s, '2026-01-05', %s)"
            " ON CONFLICT (code, snap_date) DO UPDATE SET"
            " dividend_forecast = EXCLUDED.dividend_forecast",
            (code, dividend),
        )
        if benefit is not None:
            # 登録日は「あり」になったときに入る（既定値なし、
            # Issue #614）。シードの「あり」行にもその形で入れる。
            conn.execute(
                "INSERT INTO benefits(code, benefit_status, benefit_value,"
                " created_on) VALUES (%s, %s, %s,"
                " CASE WHEN %s = 'あり' THEN CURRENT_DATE END)",
                (code, "あり" if benefit and benefit > 0 else "未設定",
                 benefit,
                 "あり" if benefit and benefit > 0 else "未設定"),
            )
    conn.commit()


def seed_dividend(conn, code, value, disc_date=None,
                  snap_date="2026-01-05", master=True):
    """配当予想を日次スナップショットへ入れる（最新開示の配当予想の
    入口、#577）。master 引数は互換のため残すが、配当予想だけでは
    優待レコードを作らない（Issue #614 でマスタ登録を廃止）。
    呼び出し側がコミットする。
    """
    conn.execute(
        "INSERT INTO daily_snapshots(code, snap_date,"
        " dividend_forecast, dividend_disc_date)"
        " VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (code, snap_date) DO UPDATE SET"
        " dividend_forecast = EXCLUDED.dividend_forecast,"
        " dividend_disc_date = EXCLUDED.dividend_disc_date",
        (code, snap_date, value, disc_date))
