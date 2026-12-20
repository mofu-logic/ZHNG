"""buy_lots.purchase_date 完全削除の仕様テスト。

2026-12-20、ろじさん決定: 全行NULLの旧「買付日」列
buy_lots.purchase_date を、DB列だけでなくAPI入出力フィールド
（schemas.py の BuyIn / BuyOut）と旧クライアント互換フォールバック
（core/trades.py create_buy が purchase_date を executed_date へ
写す処理）も含めて完全削除する。外部クライアントは無い前提。
sales 側の同名列は削除済みで、ここでは触らない。他の削除候補にも
触らない。

削除範囲（調査で判明しているもの）:
- Alembic 新規リビジョン（0031想定。並行PR #563 が 0030 を使う
  ため、down_revision は実装時に最新mainへ追随して決める。
  このテストはリビジョン番号に依存せず、削除前の既知リビジョン
  0029 から head へ上げる形で固定する）
- schemas.py（BuyIn / BuyOut）、core/trades.py（create_buy の
  引数・フォールバック・INSERT）、routes/serializers.py の
  _buy_out、ダッシュボードの死んだ別名サブクエリ
  （executed_date AS purchase_date）
- docs/data-dictionary.md と DESIGN.md の「移行元として残す」注記

残すもの（取り違え防止）:
- baseline 0001 は触らない。旧形状DB（purchase_date のみ）からの
  バックフィル（purchase_date -> executed_date）は保たれ、最終形
  では列だけが落ちる。
- buy_lots の shares（注文株数）・order_start_date・executed_date・
  executed_shares は現役で残る。
- downgrade は列だけを空（NULL）で戻し、値は復元しない。

Red / Green の区別（実装前の現行コードに対する結果）:
- Red（このPRの実装で初めて満たされる）: 下記すべて。
  新規スキーマ・移行後の列の不在、API入出力と OpenAPI に
  purchase_date が無いこと、purchase_date だけ送っても
  executed_date が埋まらないこと（フォールバック削除）、
  create_buy の引数に無いこと、web/app ソースと正典文書2件に
  purchase_date が残っていないこと。
- Green（回帰防止）: 旧形状DBのバックフィルで executed_date が
  埋まること、移行で既存行の他の値が変わらないこと、買いAPIで
  executed_date / shares が従来どおり返ること。これらは Red の
  テストの中に前提・保持確認として含める。
"""
import inspect
import os
import re
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    WEB_DIR,
    run_alembic_upgrade,
    scratch_db_url,
)

from app import services
from app.schemas import BuyIn, BuyOut

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "web" / "app"

# 削除前の既知リビジョン。削除リビジョンの番号・down_revision は
# 並行PRのマージ順で変わるため、ここから head へ上げる形にする。
_PRE_DROP_REVISION = "0029_current_price_index"

KEPT_BUY_COLUMNS = (
    "shares", "order_start_date", "executed_date", "executed_shares",
)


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
    scratch = f"{base}_drop_purchase_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch), row_factory=dict_row)
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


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


def _columns(conn, table):
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchall()
    return {r["column_name"] for r in rows}


def _seed_stock(conn, code="9999"):
    conn.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト銘柄', '東証')",
        (code,),
    )
    conn.commit()


# ------------------------------------------------------- schema: fresh DB


def test_fresh_schema_has_no_buy_purchase_date(scratch_db):
    """新規DB（upgrade head）に buy_lots.purchase_date が無いこと。"""
    run_alembic_upgrade(scratch_db_url(scratch_db.info.dbname))
    cols = _columns(scratch_db, "buy_lots")
    assert "purchase_date" not in cols, (
        "新規スキーマに buy_lots.purchase_date が残っています"
    )
    for name in KEPT_BUY_COLUMNS:
        assert name in cols, (
            f"保持対象カラムが新規スキーマにありません: buy_lots.{name}"
        )


# ------------------------------------------------- schema: migration


def test_migration_drops_purchase_date_and_keeps_rows(scratch_db):
    """既存DBへ head を適用すると列だけが落ち、行は残ること。

    downgrade では列だけが空で戻り、値は復元されないこと。
    再度 upgrade すると再び落ちること。
    """
    db = scratch_db
    _run_alembic(db.info.dbname, "upgrade", _PRE_DROP_REVISION)
    assert "purchase_date" in _columns(db, "buy_lots"), (
        "前提条件: 削除前リビジョンでは列が存在するはずです"
    )
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " purchase_date, status, order_start_date, executed_date,"
        " executed_shares)"
        " VALUES ('9999', 'テスト銘柄', 800, 100, '2026-01-05',"
        " '約定済', '2026-01-03', '2026-01-05', 100)"
    )
    db.commit()

    run_alembic_upgrade(scratch_db_url(db.info.dbname))

    assert "purchase_date" not in _columns(db, "buy_lots"), (
        "移行後も buy_lots.purchase_date が残っています"
    )
    row = db.execute(
        "SELECT code, avg_price, shares, status, order_start_date,"
        " executed_date, executed_shares FROM buy_lots"
        " WHERE code = '9999'"
    ).fetchone()
    assert row is not None, "移行で買い行が消えました"
    assert float(row["avg_price"]) == 800
    assert row["shares"] == 100
    assert row["status"] == "約定済"
    assert row["order_start_date"].isoformat() == "2026-01-03"
    assert row["executed_date"].isoformat() == "2026-01-05"
    assert row["executed_shares"] == 100

    # downgrade は列だけを空で戻し、値は復元しない。
    # 直前の SELECT のトランザクションが共有ロックを保持した
    # ままだと ALTER TABLE が待たされるため、先に確定する。
    db.commit()
    _run_alembic(db.info.dbname, "downgrade", _PRE_DROP_REVISION)
    assert "purchase_date" in _columns(db, "buy_lots")
    row = db.execute(
        "SELECT purchase_date, executed_date FROM buy_lots"
        " WHERE code = '9999'"
    ).fetchone()
    assert row["purchase_date"] is None, (
        "downgrade で purchase_date の値が復元されています"
    )
    assert row["executed_date"].isoformat() == "2026-01-05"

    db.commit()
    run_alembic_upgrade(scratch_db_url(db.info.dbname))
    assert "purchase_date" not in _columns(db, "buy_lots")


def test_legacy_backfill_still_runs_and_column_is_dropped(scratch_db):
    """旧形状DBのバックフィルは保たれ、最終形では列が落ちること。

    baseline 0001 は触らない前提の固定: purchase_date のみを持つ
    旧形状の buy_lots へ upgrade head を適用すると、executed_date
    は旧値から埋まり（Green）、purchase_date 自体は残らない（Red）。
    """
    db = scratch_db
    db.execute(
        "CREATE TABLE buy_lots("
        " id serial PRIMARY KEY, code text, name text,"
        " avg_price numeric, shares integer, purchase_date date,"
        " policy text, trigger_note text, note text,"
        " status text DEFAULT '約定済')"
    )
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " purchase_date, status) VALUES"
        " ('1111', '銘柄甲', 1000, 100, '2026-01-05', '約定済')"
    )
    db.commit()

    run_alembic_upgrade(scratch_db_url(db.info.dbname))

    row = db.execute(
        "SELECT executed_date, order_start_date, executed_shares"
        " FROM buy_lots WHERE code = '1111'"
    ).fetchone()
    assert row["executed_date"].isoformat() == "2026-01-05"
    assert row["order_start_date"] is None
    assert row["executed_shares"] == 100
    assert "purchase_date" not in _columns(db, "buy_lots"), (
        "旧形状DBの移行後も buy_lots.purchase_date が残っています"
    )


# ------------------------------------------------------------------- API


def test_buy_schemas_have_no_purchase_date(client, db):
    """BuyIn / BuyOut と OpenAPI の入出力に purchase_date が無いこと。"""
    assert "purchase_date" not in BuyIn.model_fields
    assert "purchase_date" not in BuyOut.model_fields
    # 残る日付・株数フィールドは従来どおりある。
    for name in ("order_start_date", "executed_date",
                 "executed_shares", "shares"):
        assert name in BuyIn.model_fields
        assert name in BuyOut.model_fields

    doc = client.get("/openapi.json").json()
    schemas = doc["components"]["schemas"]
    for name in ("BuyIn", "BuyOut"):
        assert "purchase_date" not in schemas[name]["properties"], (
            f"OpenAPI の {name} に purchase_date が残っています"
        )


def test_buys_api_has_no_purchase_date(client, db):
    _seed_stock(db)
    r = client.post(
        "/api/v1/buys",
        json={"code": "9999", "name": "テスト銘柄", "avg_price": 800,
              "shares": 100, "executed_date": "2026-11-20",
              "executed_shares": 100, "status": "約定済"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert "purchase_date" not in body, (
        "買いAPI応答に purchase_date が残っています"
    )
    # 残る項目は従来どおり返る。
    assert body["shares"] == 100
    assert body["executed_date"] == "2026-11-20"
    listed = client.get("/api/v1/buys").json()
    assert listed, "買いの一覧が空です（前提条件）"
    assert "purchase_date" not in listed[0]
    assert listed[0]["executed_date"] == "2026-11-20"


def test_buys_api_purchase_date_no_longer_fills_executed_date(client, db):
    """旧クライアント互換フォールバックが無いこと。

    purchase_date だけを送っても executed_date は埋まらない
    （フィールド自体が無いため無視される）。
    """
    _seed_stock(db)
    r = client.post(
        "/api/v1/buys",
        json={"code": "9999", "name": "テスト銘柄", "avg_price": 800,
              "shares": 100, "purchase_date": "2026-11-20",
              "status": "注文中"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["executed_date"] is None, (
        "purchase_date から executed_date へのフォールバックが"
        "残っています"
    )
    assert "purchase_date" not in body
    row = db.execute(
        "SELECT executed_date FROM buy_lots WHERE code = '9999'"
    ).fetchone()
    assert row["executed_date"] is None


def test_create_buy_signature_has_no_purchase_date():
    """サービス層 create_buy の引数に purchase_date が無いこと。"""
    params = inspect.signature(services.create_buy).parameters
    assert "purchase_date" not in params, (
        "create_buy に purchase_date 引数が残っています"
    )
    assert "executed_date" in params


# ------------------------------------------------------------ source/docs


def test_app_source_has_no_purchase_date():
    """web/app のソースに purchase_date が残っていないこと。

    ダッシュボードの死んだ別名サブクエリ（executed_date AS
    purchase_date）、serializers の _buy_out、schemas、trades の
    残りを一括で固定する。移行コードは web/migrations/ 側にあり、
    baseline 0001 のバックフィルは対象外。
    """
    suffixes = {".py", ".html", ".sql", ".css", ".js"}
    pattern = re.compile(r"\bpurchase_date\b")
    offenders = []
    for path in sorted(APP_DIR.rglob("*")):
        if "__pycache__" in path.parts or path.suffix not in suffixes:
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(APP_DIR)))
    assert not offenders, (
        "purchase_date が web/app ソースに残っています: "
        + ", ".join(offenders)
    )


def test_docs_have_no_purchase_date_note():
    """正典文書の「移行元として残す」注記が消えていること。"""
    for rel in ("docs/data-dictionary.md", "DESIGN.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "purchase_date" not in text, (
            f"{rel} に purchase_date の記述が残っています"
        )
