"""Shared fixtures for the stock-app test suite.

Pure-function tests need no database. DB-backed tests use the database
named by TEST_DATABASE_URL (falling back to DATABASE_URL); when no test
database is reachable they are skipped, so the suite still runs anywhere.

Local run (against the dev stack on ubuntu):
    TEST_DATABASE_URL=postgresql://stock:***@localhost:5432/stock_test \
    PYTHONPATH=web pytest tests --cov=app --cov-report=term-missing
"""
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

# The imports below intentionally come after the sys.path and
# DATABASE_URL setup above: app reads DATABASE_URL at import time,
# so they cannot move to the top of the file (E402 is expected here).
import psycopg  # noqa: E402
import pytest  # noqa: E402
from hypothesis import settings as _hypothesis_settings  # noqa: E402
from psycopg.conninfo import conninfo_to_dict  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from app import fetch_service, main  # noqa: E402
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

# fetch_all (#137) refuses to start while the market is open, so
# tests that run it must not depend on the wall clock. Pin them to
# a trading day after the close: Wednesday 2026-11-25 20:00 JST
# (the same date the #137 window tests use). At that time the
# snapshots belong to that same trading day.
FROZEN_FETCH_TIME = datetime(2026, 11, 25, 20, 0, tzinfo=JST)


def freeze_fetch_time(monkeypatch, moment=FROZEN_FETCH_TIME):
    """Pin datetime.now() in fetch_service, main and routes/holdings
    to the given moment."""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return moment.replace(tzinfo=None)
            return moment.astimezone(tz)

    monkeypatch.setattr(fetch_service, "datetime", FrozenDateTime)
    monkeypatch.setattr(main, "datetime", FrozenDateTime)
    monkeypatch.setattr(holdings_routes, "datetime", FrozenDateTime)

TABLES = [
    "quotation_imports",
    "asset_items",
    "expense_items",
    "app_logs",
    "ai_connections",
    "ai_skills",
    "ai_consultations",
    "ai_ir_check_items",
    "ai_ir_check_runs",
    "ai_tool_results",
    "ai_request_templates",
    "benefits",
    "stock_judgments",
    "candidates",
    "dividend_changes",
    "daily_snapshots",
    "price_points",
    "fetch_runs",
    "sales",
    "buy_lots",
    "dividend_benefits",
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


def run_alembic_upgrade(db_url):
    """指定した DB へ alembic upgrade head を適用する（Issue #239）。

    Alembic 設定は web/alembic.ini、env.py は DB URL を
    app.config.DATABASE_URL（環境変数 DATABASE_URL）から取る前提で、
    対象 DB の URL を環境変数で渡してサブプロセスで実行する。
    """
    env = dict(os.environ, DATABASE_URL=db_url)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI),
         "upgrade", "head"],
        cwd=WEB_DIR, env=env, capture_output=True, text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        "alembic upgrade head が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    return result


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
    conn.commit()
    yield conn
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
        ai_context, "fetch_financial_series",
        lambda code: {"status": "ok", "stock_code": code,
                      "text": f"銘柄コード {code} の開示書類の財務系列"
                              "（出典: EDINET、単位: 百万円）",
                      "reason": None})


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
        conn.execute(
            "INSERT INTO price_points(code, captured_at, price)"
            " VALUES (%s, now(), %s)",
            (code, price),
        )
    if dividend is not None:
        conn.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto) VALUES (%s, %s, %s)",
            (code, dividend, dividend),
        )
        if benefit is not None:
            conn.execute(
                "INSERT INTO benefits(code, benefit_status, benefit_value)"
                " VALUES (%s, %s, %s)",
                (code, "あり" if benefit and benefit > 0 else "未設定",
                 benefit),
            )
    conn.commit()
