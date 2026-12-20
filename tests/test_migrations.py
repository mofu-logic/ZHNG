"""Issue #239: DBスキーマ管理を schema.sql の起動時全適用から
Alembic へ移行する。

合意済み仕様（このファイルがその実行可能な形）:

1. 現行 schema.sql の到達状態が baseline リビジョンになる。空DBに
   `alembic upgrade head` で現行と同じスキーマが構築できる。
2. 起動時の自動適用（db.py の initialize_database 内の
   conn.execute(SCHEMA)）は廃止される。アプリは起動しても
   テーブルを作らない。マイグレーションはデプロイ時に明示実行する。
3. 口座区分の許可リストの正は app.config.ACCOUNT_TYPES のまま。
   マイグレーション側に許可値のリテラルを複写せず、baseline は
   実行時に ACCOUNT_TYPES から生成する。
4. 配置: Alembic 設定は web/alembic.ini、マイグレーションは
   web/migrations/（env.py は DB URL を app.config.DATABASE_URL
   から取る）。web/app/schema.sql は削除される。
5. 旧データのバックフィル（buy_lots の purchase_date ->
   executed_date、executed_shares の補完）は baseline で保たれる。

Red の確認（実装前の現行コードに対する結果）: web/alembic.ini と
web/migrations/ が無いため upgrade は失敗し、SCHEMA 定数と
schema.sql がまだ存在するため自己適用の否定テストも失敗する。
いずれも「alembic パッケージが無い」ではなく仕様側の理由で
失敗すること。
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from conftest import (
    DB_AVAILABLE,
    TABLES,
    TEST_DB_URL,
    run_alembic_upgrade,
    scratch_db_url,
)

from app import db as app_db
from app import main
from app.config import ACCOUNT_TYPES

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
APP_DIR = WEB_DIR / "app"
MIGRATIONS_DIR = WEB_DIR / "migrations"

ALLOWLIST_CONSTRAINTS = [
    "holdings_account_type_allowlist",
    "holding_events_account_type_allowlist",
    "buy_lots_account_type_allowlist",
    "sales_account_type_allowlist",
]

# 旧レガシー列（現行 schema.sql が DROP 済みの列）。baseline 適用後の
# スキーマに残っていてはならない。
DROPPED_COLUMNS = {
    "holdings": ["custody_type", "lent_shares", "ordered_shares",
                 "updated_at"],
    "holding_events": ["custody_type_before", "lent_shares_before",
                       "ordered_shares_before"],
    "sales": ["purchase_date", "shares"],
    "buy_lots": ["purchase_date"],
    "daily_snapshots": ["source", "captured_at"],
    "dividend_benefits": ["info_updated_on"],
}

# 新モデルの列（現行 schema.sql の到達状態に含まれる列）。
NEW_MODEL_COLUMNS = {
    "holding_events": [
        "broker", "event_date", "price", "abs_shares", "abs_avg_price",
        "corrects_event_id", "voided_at", "not_in_baseline", "ratio",
        "event_group_id", "ratio_from", "ratio_to",
    ],
    "daily_snapshots": ["equity_ratio"],
    "holdings": ["broker"],
    "buy_lots": ["broker", "account_type", "order_start_date",
                 "executed_date", "executed_shares", "cancelled_at"],
    "sales": ["broker", "account_type", "cancelled_at"],
}


# ---------------------------------------------------------------- helpers


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    """まっさらな使い捨てデータベース（テストごとに作り直す）。"""
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_mig_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _upgrade(conn):
    run_alembic_upgrade(scratch_db_url(conn.info.dbname))


def _tables(conn):
    # 実テーブルだけを数える。現在値 VIEW（#441）はテーブルでは
    # ないため、TABLES（TRUNCATE 対象）との一致には含めない。
    return {
        row[0]
        for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'"
            " AND table_type = 'BASE TABLE'"
        ).fetchall()
    }


def _columns(conn, table):
    return {
        row[0]
        for row in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        ).fetchall()
    }


# ------------------------------------------------------- upgrade head


def test_upgrade_head_builds_all_tables(scratch_db):
    _upgrade(scratch_db)
    assert _tables(scratch_db) == set(TABLES) | {"alembic_version"}


def test_upgrade_head_is_idempotent(scratch_db):
    _upgrade(scratch_db)
    _upgrade(scratch_db)  # 2回目もエラーにならず head のまま
    assert _tables(scratch_db) == set(TABLES) | {"alembic_version"}
    count = scratch_db.execute(
        "SELECT count(*) FROM alembic_version"
    ).fetchone()[0]
    assert count == 1


def test_upgrade_head_schema_matches_current_structure(scratch_db):
    _upgrade(scratch_db)

    # 口座区分の許可リスト CHECK 制約: 許可値が ACCOUNT_TYPES と
    # 完全一致すること。
    constraints = {
        row[0]
        for row in scratch_db.execute(
            "SELECT conname FROM pg_constraint WHERE conname = ANY(%s)",
            (ALLOWLIST_CONSTRAINTS,),
        ).fetchall()
    }
    assert constraints == set(ALLOWLIST_CONSTRAINTS)
    for name in ALLOWLIST_CONSTRAINTS:
        row = scratch_db.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conname = %s",
            (name,),
        ).fetchone()
        values = set(re.findall(r"'([^']+)'", row[0]))
        assert values == set(ACCOUNT_TYPES), (
            f"{name} の許可値が ACCOUNT_TYPES と一致しません: {row[0]}"
        )

    # holdings / holding_events は NOT NULL + CHECK、
    # buy_lots / sales は NULL 許容 + CHECK。
    for table, nullable in (
        ("holdings", "NO"),
        ("holding_events", "NO"),
        ("buy_lots", "YES"),
        ("sales", "YES"),
    ):
        row = scratch_db.execute(
            "SELECT is_nullable FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s"
            " AND column_name = 'account_type'",
            (table,),
        ).fetchone()
        assert row is not None and row[0] == nullable, (
            f"{table}.account_type の NULL 許容が想定と違います"
        )

    # holdings の一意インデックスは
    # (code, account_type, broker) NULLS NOT DISTINCT。
    row = scratch_db.execute(
        "SELECT indexdef FROM pg_indexes"
        " WHERE indexname = 'holdings_code_account_uidx'"
    ).fetchone()
    assert row is not None, "holdings_code_account_uidx がありません"
    indexdef = row[0].upper()
    assert "UNIQUE" in indexdef
    assert "NULLS NOT DISTINCT" in indexdef
    assert "WHERE" not in indexdef, "部分インデックスになっています"
    for column in ("CODE", "ACCOUNT_TYPE", "BROKER"):
        assert column in indexdef, (
            f"一意インデックスに {column} が含まれていません: {row[0]}"
        )

    # 削除済みレガシー列が無いこと。
    for table, dropped in DROPPED_COLUMNS.items():
        cols = _columns(scratch_db, table)
        for column in dropped:
            assert column not in cols, (
                f"削除済みの {table}.{column} が残っています"
            )

    # 新モデルの列・テーブルがあること。
    for table, expected in NEW_MODEL_COLUMNS.items():
        cols = _columns(scratch_db, table)
        for column in expected:
            assert column in cols, f"{table}.{column} がありません"
    for table in ("brokers", "trading_holidays", "trading_calendar_state"):
        assert table in _tables(scratch_db), f"{table} がありません"


def test_upgrade_head_creates_current_price_index(scratch_db):
    # current_prices VIEW（銘柄ごとに終値のある直近行を取る）が
    # daily_snapshots の全件走査にならないよう、終値のある行だけを
    # (code, snap_date DESC) で引ける部分インデックスを持つこと。
    # close_price は INCLUDE でインデックスだけから読める形にする。
    _upgrade(scratch_db)
    row = scratch_db.execute(
        "SELECT indexdef FROM pg_indexes"
        " WHERE indexname = 'daily_snapshots_current_price_idx'"
        " AND tablename = 'daily_snapshots'"
    ).fetchone()
    assert row is not None, (
        "daily_snapshots_current_price_idx がありません"
    )
    indexdef = row[0].upper()
    assert "(CODE, SNAP_DATE DESC)" in indexdef, row[0]
    assert "INCLUDE (CLOSE_PRICE)" in indexdef, row[0]
    assert "WHERE (CLOSE_PRICE IS NOT NULL)" in indexdef, row[0]
    assert "UNIQUE" not in indexdef, row[0]


def _run_alembic(dbname, *args):
    env = dict(os.environ, DATABASE_URL=scratch_db_url(dbname))
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c",
         str(WEB_DIR / "alembic.ini"), *args],
        cwd=WEB_DIR, env=env, capture_output=True, text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    return result


def _current_price_indexdef(conn):
    row = conn.execute(
        "SELECT indexdef FROM pg_indexes"
        " WHERE indexname = 'daily_snapshots_current_price_idx'"
        " AND tablename = 'daily_snapshots'"
    ).fetchone()
    return row[0] if row else None


def _assert_current_price_indexdef(indexdef):
    assert indexdef is not None, (
        "daily_snapshots_current_price_idx がありません"
    )
    upper = indexdef.upper()
    assert "(CODE, SNAP_DATE DESC)" in upper, indexdef
    assert "INCLUDE (CLOSE_PRICE)" in upper, indexdef
    assert "WHERE (CLOSE_PRICE IS NOT NULL)" in upper, indexdef
    assert "UNIQUE" not in upper, indexdef


def test_upgrade_0029_with_preexisting_current_price_index(scratch_db):
    # 本番ではデプロイ後の応急措置として同名インデックスを先に
    # 手作業で作成し、0029 の IF NOT EXISTS で取り込んだ。
    # その経路（既存インデックスがある状態から upgrade する）を
    # 回帰テストに固定する。IF NOT EXISTS を外すと既存と衝突して
    # 失敗し、インデックス定義を壊すと downgrade 後の再 upgrade
    # で作り直された定義の照合で失敗する。
    db = scratch_db
    _run_alembic(db.info.dbname, "upgrade", "0028_current_prices_view")
    assert _current_price_indexdef(db) is None, (
        "前提条件: 0028 時点ではインデックスが無いはずです"
    )
    db.execute(
        "CREATE INDEX daily_snapshots_current_price_idx"
        " ON daily_snapshots (code, snap_date DESC)"
        " INCLUDE (close_price)"
        " WHERE close_price IS NOT NULL"
    )
    db.commit()

    _run_alembic(db.info.dbname, "upgrade", "0029_current_price_index")

    _assert_current_price_indexdef(_current_price_indexdef(db))
    version = db.execute(
        "SELECT version_num FROM alembic_version"
    ).fetchone()[0]
    assert version == "0029_current_price_index", version

    # downgrade で落ち、再 upgrade で定義どおり作り直されること。
    _run_alembic(db.info.dbname, "downgrade", "0028_current_prices_view")
    assert _current_price_indexdef(db) is None, (
        "downgrade 後もインデックスが残っています"
    )
    _run_alembic(db.info.dbname, "upgrade", "0029_current_price_index")
    _assert_current_price_indexdef(_current_price_indexdef(db))


# ------------------------------------------- 許可値を複写しないこと


def test_migration_files_do_not_duplicate_allowlist_literals():
    assert MIGRATIONS_DIR.is_dir(), "web/migrations/ が存在しません"
    files = sorted(MIGRATIONS_DIR.rglob("*.py"))
    assert files, "web/migrations/ にマイグレーションがありません"
    for path in files:
        text = path.read_text(encoding="utf-8")
        for account_type in ACCOUNT_TYPES:
            assert f"'{account_type}'" not in text, (
                f"{path} に許可値 '{account_type}' のリテラルが"
                "複写されています（正は ACCOUNT_TYPES）"
            )
            assert f'"{account_type}"' not in text, (
                f"{path} に許可値 \"{account_type}\" のリテラルが"
                "複写されています（正は ACCOUNT_TYPES）"
            )


# ------------------------------------------- アプリは自己適用しない


def test_app_db_has_no_schema_constant():
    assert not hasattr(app_db, "SCHEMA"), (
        "app.db に SCHEMA 定数が残っています"
    )


def test_schema_sql_file_is_removed():
    assert not (APP_DIR / "schema.sql").exists(), (
        "web/app/schema.sql がまだ存在します"
    )


def test_db_py_source_has_no_create_table():
    source = (APP_DIR / "db.py").read_text(encoding="utf-8")
    assert "CREATE TABLE" not in source


def test_main_does_not_expose_schema():
    assert not hasattr(main, "SCHEMA"), (
        "app.main が SCHEMA を公開しています"
    )


def test_initialize_database_creates_no_tables(scratch_db):
    # 空の DB に対して initialize_database を呼んでもアプリの
    # テーブルが作られないこと。設定テーブル不在で例外になるのは
    # 可（その場合もテーブルが作られていないことを確認する）。
    try:
        app_db.initialize_database(scratch_db)
    except Exception:
        scratch_db.rollback()
    created = _tables(scratch_db)
    assert not (created & set(TABLES)), (
        f"initialize_database がテーブルを作りました: {sorted(created)}"
    )
    assert "alembic_version" not in created


# ------------------------------------------------------- バックフィル


def test_baseline_backfills_legacy_buy_lots(scratch_db):
    # 旧形状の buy_lots（purchase_date のみで executed_* 列が無い）
    # を持つ DB に baseline を適用すると、約定日・約定株数の
    # バックフィルが保たれること。
    scratch_db.execute(
        "CREATE TABLE buy_lots("
        " id serial PRIMARY KEY, code text, name text,"
        " avg_price numeric, shares integer, purchase_date date,"
        " policy text, trigger_note text, note text,"
        " status text DEFAULT '約定済')"
    )
    scratch_db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " purchase_date, status) VALUES"
        " ('1111', '銘柄甲', 1000, 100, '2026-01-05', '約定済'),"
        " ('2222', '銘柄乙', 2000, 50, '2026-01-06', '注文中'),"
        " ('3333', '銘柄丙', 3000, 40, '2026-01-07', '一部約定')"
    )
    scratch_db.commit()

    _upgrade(scratch_db)

    rows = {
        row[0]: (row[1], row[2])
        for row in scratch_db.execute(
            "SELECT code, executed_date, executed_shares FROM buy_lots"
        ).fetchall()
    }
    # executed_date は purchase_date から埋まる。
    assert rows["1111"][0].isoformat() == "2026-01-05"
    assert rows["2222"][0].isoformat() == "2026-01-06"
    assert rows["3333"][0].isoformat() == "2026-01-07"
    # executed_shares は約定済は shares 全数、それ以外は 0。
    assert rows["1111"][1] == 100
    assert rows["2222"][1] == 0
    assert rows["3333"][1] == 0
