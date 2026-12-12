"""Issue #88: 月あたり所得の目標（target_monthly_income）の出所を
「保存値」から「再計算」へ統一する仕様テスト。

確定仕様（2026-12-04、ろじさん決定）:

1. target_monthly_income の「保存」をやめる。update_settings は
   settings テーブルに target_monthly_income 行を書き込まない。
2. 表示箇所（保有株一覧ダッシュボードの目標表示、設定画面/API）は
   すべて再計算に統一する。計算式は
   年間配当目標 ×（1 − 税率）÷ 12 の四捨五入。再計算の正は
   年間配当目標（target_dividend_total）と税率（tax_rate）だけ。
3. settings テーブルに残っている既存の target_monthly_income 行は、
   新しい Alembic リビジョン（0003、
   down_revision=0002_judgment_updated_on）で削除する。
4. 表示値は現行と変わらない（本番の現在値: 年間配当目標 2,700,000・
   税率 20.315% → 179,291）。

Red / Green の区別（実装前の現行コードに対する結果）:

- Red（この Issue の実装で初めて満たされる）:
  - update_settings が target_monthly_income 行を保存しないこと
  - ダッシュボードの目標表示が保存値ではなく再計算値になること
  - Alembic リビジョン 0003 が存在し 0002 から繋がること
  - リビジョン 0003 の適用で既存の target_monthly_income 行が
    削除され、他の設定行は残ること
- Green（回帰防止。現行コードでも満たされ、変更後も保たれる）:
  - settings_view / 設定 API の target_monthly_income が
    再計算値 179,291 であること。なお settings_view の再計算自体は
    tests/test_properties.py が、設定 API の再計算表示は
    tests/test_endpoints.py::test_settings_monthly_target_is_derived
    が既にカバーしている。ここでは本番の現在値
    （2,700,000 / 20.315% → 179,291）での固定だけを追加する。
"""
import os
import re
import subprocess
import sys

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from conftest import (
    ALEMBIC_INI,
    DB_AVAILABLE,
    TEST_DB_URL,
    WEB_DIR,
    scratch_db_url,
)

from app.settings import get_settings, settings_view

VERSIONS_DIR = WEB_DIR / "migrations" / "versions"

# 本番の現在値（仕様 4）。
ANNUAL_TARGET = 2700000
TAX_RATE_PCT = 20.315
TAX_RATE = 0.20315
EXPECTED_MONTHLY = 179291
# 実在しないはずの古い保存値。表示に混ざれば一目で分かる値にする。
STALE_MONTHLY = 999999


# ---------------------------------------------------------------- helpers


def _put_setting(conn, key, value):
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (%s, %s)"
        " ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value",
        (key, value),
    )
    conn.commit()


def _settings(conn):
    return {
        r["key"]: r["value"]
        for r in conn.execute("SELECT key, value FROM settings").fetchall()
    }


def _seed_production_settings(conn, *, with_stale_monthly=False):
    _put_setting(conn, "target_dividend_total", str(ANNUAL_TARGET))
    _put_setting(conn, "tax_rate", str(TAX_RATE))
    _put_setting(conn, "target_yield_buy", "0.03")
    _put_setting(conn, "target_yield_now", "0.035")
    _put_setting(conn, "target_yield_portfolio", "0.04")
    if with_stale_monthly:
        _put_setting(conn, "target_monthly_income", str(STALE_MONTHLY))


# ------------------------------------------- (a) 保存しないこと


def test_update_settings_does_not_store_target_monthly_income(client, db):
    """設定を保存しても settings に target_monthly_income 行が無い。"""
    r = client.put(
        "/api/v1/settings",
        json={
            "tax_rate_pct": TAX_RATE_PCT,
            "target_dividend_total": ANNUAL_TARGET,
            "target_yield_buy_pct": 3.0,
            "target_yield_now_pct": 3.5,
            "target_yield_portfolio_pct": 4.0,
        },
    )
    assert r.status_code == 200
    rows = _settings(db)
    assert "target_monthly_income" not in rows, (
        "update_settings が target_monthly_income を保存しています: "
        f"{rows.get('target_monthly_income')}"
    )
    # 保存の正である年間配当目標と税率は従来どおり保存される。
    assert float(rows["target_dividend_total"]) == ANNUAL_TARGET
    assert float(rows["tax_rate"]) == pytest.approx(TAX_RATE)


# ------------------------------------------- (b) ダッシュボードは再計算


def test_dashboard_target_monthly_is_recalculated_not_stored(client, db):
    """古い保存値が残っていてもダッシュボードの目標は再計算値になる。

    settings に target_monthly_income=999999 という実在しないはずの
    古い保存値を直接入れた状態でも、目標は
    2,700,000 × (1 − 0.20315) ÷ 12 = 179,291 と表示されること。
    """
    _seed_production_settings(db, with_stale_monthly=True)
    r = client.get("/")
    assert r.status_code == 200
    assert "179,291" in r.text
    assert "999,999" not in r.text


# ------------------------------------------- (c) 設定まわりの表示（Green）


def test_settings_view_monthly_target_at_production_values(db):
    """settings_view の再計算値が本番の現在値で 179,291 になる。"""
    _seed_production_settings(db, with_stale_monthly=True)
    view = settings_view(get_settings(db))
    assert view["target_monthly_income"] == EXPECTED_MONTHLY


def test_settings_api_monthly_target_at_production_values(client, db):
    """設定 API の target_monthly_income が再計算値 179,291 になる。"""
    _seed_production_settings(db, with_stale_monthly=True)
    got = client.get("/api/v1/settings").json()
    assert got["target_monthly_income"] == EXPECTED_MONTHLY


# ------------------------------------------- (d) Alembic リビジョン 0003


def test_revision_0003_exists_and_chains_from_0002():
    """0003 リビジョンが存在し、down_revision が 0002 を指すこと。"""
    files = sorted(p.name for p in VERSIONS_DIR.glob("0003*.py"))
    assert files, (
        "0003 リビジョンのファイルが web/migrations/versions/ にありません: "
        f"{sorted(p.name for p in VERSIONS_DIR.glob('*.py'))}"
    )
    text = (VERSIONS_DIR / files[0]).read_text(encoding="utf-8")
    assert re.search(
        r"down_revision\s*=\s*['\"]0002_judgment_updated_on['\"]", text
    ), "0003 の down_revision は 0002_judgment_updated_on でなければなりません"
    assert re.search(r"(?m)^revision\s*=\s*['\"]0003", text), (
        "0003 の revision は 0003 で始まらなければなりません"
    )


def _run_alembic(db_url, revision):
    env = dict(os.environ, DATABASE_URL=db_url)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI),
         "upgrade", revision],
        cwd=WEB_DIR, env=env, capture_output=True, text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        f"alembic upgrade {revision} が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    """まっさらな使い捨てデータベース（test_migrations.py の流儀）。"""
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_monthly88_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def test_revision_0003_deletes_stored_target_monthly_income(scratch_db):
    """0002 まで適用した DB に head を適用すると保存行だけが消える。"""
    url = scratch_db_url(scratch_db.info.dbname)
    _run_alembic(url, "0002_judgment_updated_on")

    # 本番の形: 既存の保存値と、残すべき他の設定行を用意する。
    for key, value in (
        ("target_monthly_income", str(EXPECTED_MONTHLY)),
        ("target_dividend_total", str(ANNUAL_TARGET)),
        ("tax_rate", str(TAX_RATE)),
    ):
        scratch_db.execute(
            "INSERT INTO settings(key, value) VALUES (%s, %s)", (key, value)
        )
    scratch_db.commit()

    _run_alembic(url, "head")

    rows = {
        row[0]: row[1]
        for row in scratch_db.execute(
            "SELECT key, value FROM settings"
        ).fetchall()
    }
    assert "target_monthly_income" not in rows
    assert rows.get("target_dividend_total") == str(ANNUAL_TARGET)
    assert rows.get("tax_rate") == str(TAX_RATE)
    version = scratch_db.execute(
        "SELECT version_num FROM alembic_version"
    ).fetchone()[0]
    # head は 0014 以降（後続マイグレーションで進む）。
    assert int(version[:4]) >= 14, (
        f"head は 0014 以降のリビジョンのはずです: {version}"
    )
