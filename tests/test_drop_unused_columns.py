"""未使用カラム削除（refactor/drop-unused-columns）の仕様テスト。

カラム棚卸し（コードでの読み書きと本番データの実態を突き合わせた
調査）で削除が決まった列のうち price_points の2列を除く12列について（price_points 自体は #441 で廃止）、スキーマ・移行・API・
インポート・ソースの各面から「もう存在しない」ことを固定する。

削除対象（12列）:
- holdings: custody_type（保管区分）、lent_shares（貸株数）、
  ordered_shares（発注数）、updated_at
- holding_events: custody_type_before、lent_shares_before、
  ordered_shares_before
- sales: purchase_date、shares
- daily_snapshots: source、captured_at
- dividend_benefits: info_updated_on

残すもの（削除対象と取り違えやすいもの）:
- buy_lots の shares（注文株数。purchase_date はその後の
  2026-12-20 決定で完全削除対象になり、固定は
  tests/test_drop_purchase_date.py へ移った）
- daily_snapshots の prev_close と日次データ列一式（将来のグラフ用）
- daily_snapshots の day_high / day_low / volume
  （price_points 自体は #441 で廃止され、現在値は
  daily_snapshots 由来 VIEW になった）

株価取得の保存処理（daily_snapshots への INSERT）が
対象カラムなしで動くことは、既存の tests/test_fetch.py（フェイク
HTTPでの通しテスト）が新しいスキーマに対して通ることで担保される
ため、このファイルでは専用テストを持たない。新しいスキーマでは
対象カラム自体が存在しないので、INSERT が旧カラムを参照したまま
なら test_fetch 側が失敗する。

Red / Green の区別（実装前の現行コードに対する結果）:

- Red（このPRの実装で初めて満たされる）:
  - 新規DB（Alembic の baseline を適用した素のスキーマ）に対象12列が
    存在しないこと
  - 旧スキーマ相当（対象列あり＋データあり）のDBへ baseline を
    適用すると、対象列だけが落ち、行数と残りのカラムの値が
    変わらないこと。再適用してもエラーにならないこと（冪等）
  - 保有・売り・配当マスタのAPI応答に対象フィールドが含まれない
    こと
  - CSVインポートの対応付け候補（services.IMPORT_FIELDS）と
    保有株一覧のインポートフォームから対象3項目が消えていること
  - web/app のソース（移行コードの置き場所である db.py と
    schema.sql を除く）に対象カラム名が残っていないこと
- Green（回帰防止。現行コードでも満たされ、変更後も保たれる）:
  - 保持対象のカラム（buy_lots.shares、daily_snapshots.
    prev_close 等）が新規
    スキーマに存在すること
  - 買いAPIの応答に executed_date / shares が従来どおり
    含まれること
  - 保有イベントAPIの応答に対象の *_before 3件が含まれないこと
    （現行の HoldingEventOut にもともと含まれていない）
  - 対応付けなし項目を除いたCSVインポートが従来どおり動くこと
"""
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
    seed_settings,
)

from app.services import IMPORT_FIELDS

APP_DIR = Path(__file__).resolve().parent.parent / "web" / "app"

# 削除対象: テーブル名 -> カラム名の列
DROPPED = {
    "holdings": ("custody_type", "lent_shares", "ordered_shares",
                 "updated_at"),
    "holding_events": ("custody_type_before", "lent_shares_before",
                       "ordered_shares_before"),
    "sales": ("purchase_date", "shares"),
    "daily_snapshots": ("source", "captured_at"),
    "dividend_benefits": ("info_updated_on",),
}

# 旧スキーマ相当を再現するための、対象カラムの旧定義（型つき）
_OLD_COLUMN_DEFS = {
    "holdings": (
        ("custody_type", "text"),
        ("lent_shares", "integer DEFAULT 0"),
        ("ordered_shares", "integer DEFAULT 0"),
        ("updated_at", "timestamptz DEFAULT now()"),
    ),
    "holding_events": (
        ("custody_type_before", "text"),
        ("lent_shares_before", "integer"),
        ("ordered_shares_before", "integer"),
    ),
    "sales": (
        ("purchase_date", "date"),
        ("shares", "integer"),
    ),
    "daily_snapshots": (
        ("source", "text"),
        ("captured_at", "timestamptz"),
    ),
    "dividend_benefits": (
        ("info_updated_on", "date"),
    ),
    # buy_lots.purchase_date は 0031 で削除済みだが、旧形状のDBには
    # あり baseline 0001 のバックフィルが参照する。再適用の最後に
    # 0031 が再び落とす（固定は test_drop_purchase_date.py）。
    "buy_lots": (
        ("purchase_date", "date"),
    ),
}

# 保持対象: テーブル名 -> 残るはずのカラム名の列
KEPT = {
    "buy_lots": ("executed_date", "shares"),
    "sales": ("buy_price", "sell_price", "sell_shares",
              "executed_shares"),
    "daily_snapshots": ("close_price", "prev_close", "open_price",
                        "day_high", "day_low", "volume",
                        "market_cap_m"),
    "holdings": ("avg_price", "shares"),
    "dividend_benefits": ("dividend_forecast", "created_on"),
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
    scratch = f"{base}_drop_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch), row_factory=dict_row)
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _apply_baseline(conn):
    run_alembic_upgrade(scratch_db_url(conn.info.dbname))


def _reapply_baseline(conn):
    """旧形状のDBへ baseline を適用し直す。

    Alembic では適用済みリビジョンは再実行されないため、旧形状の
    DB は「baseline 未適用」（alembic_version が無い）として
    提示してから upgrade する。baseline の SQL が冪等で旧形状を
    到達状態へ寄せること自体は従来どおり固定する。
    """
    conn.execute("DROP TABLE IF EXISTS alembic_version")
    conn.commit()
    _apply_baseline(conn)


def _columns(conn, table, schema="public"):
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name = %s",
        (schema, table),
    ).fetchall()
    return {r["column_name"] for r in rows}


def _recreate_old_columns(conn):
    """削除対象カラムを旧定義で足し戻し、旧スキーマ相当にする。"""
    for table, defs in _OLD_COLUMN_DEFS.items():
        for name, type_def in defs:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS"
                f" {name} {type_def}"
            )
    conn.commit()


def _seed_old_rows(conn):
    """対象カラムに値を持つ行と、保持対象カラムの値を各テーブルへ。"""
    conn.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')"
    )
    conn.execute(
        "INSERT INTO holdings(code, account_type, custody_type,"
        " avg_price, shares, lent_shares, ordered_shares, updated_at)"
        " VALUES ('9999', '特定', '保護預り', 800, 100, 10, 5, now())"
    )
    conn.execute(
        "INSERT INTO holding_events(code, account_type, kind,"
        " source_type, source_id, delta_shares, shares_before,"
        " shares_after, avg_price_before, avg_price_after,"
        " lent_shares_before, ordered_shares_before,"
        " custody_type_before)"
        " VALUES ('9999', '特定', 'add', 'manual', NULL, 100, 0, 100,"
        " NULL, 800, 1, 2, '代用')"
    )
    conn.execute(
        "INSERT INTO sales(code, name, buy_price, shares,"
        " purchase_date, sell_price, sell_shares, executed_shares,"
        " profit, status)"
        " VALUES ('9999', 'テスト銘柄', 800, 100, '2026-01-05', 1000,"
        " 100, 100, 20000, '約定済')"
    )
    conn.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " executed_date, status)"
        " VALUES ('9999', 'テスト銘柄', 800, 100, '2026-01-05', '約定済')"
    )
    conn.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, open_price, day_high, day_low, volume,"
        " captured_at, source)"
        " VALUES ('9999', '2026-11-27', 1000, 990, 995, 1010, 980,"
        " 12345, now(), 'test')"
    )
    conn.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " info_updated_on) VALUES ('9999', 40, '2026-11-01')"
    )
    conn.commit()


def _count(conn, table):
    return conn.execute(
        f"SELECT count(*) AS c FROM {table}"
    ).fetchone()["c"]


def _seed_stock(conn, code="9999"):
    conn.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト銘柄', '東証')",
        (code,),
    )
    conn.commit()


# ------------------------------------------------------- schema: fresh DB


def test_fresh_schema_has_no_unused_columns(scratch_db):
    """新規DB（素のスキーマ）に対象12列がなく、保持列はあること。"""
    _apply_baseline(scratch_db)
    for table, names in DROPPED.items():
        cols = _columns(scratch_db, table)
        for name in names:
            assert name not in cols, (
                f"新規スキーマに削除対象カラムが残っています:"
                f" {table}.{name}"
            )
    for table, names in KEPT.items():
        cols = _columns(scratch_db, table)
        for name in names:
            assert name in cols, (
                f"保持対象カラムが新規スキーマにありません:"
                f" {table}.{name}"
            )


# ------------------------------------------------- schema: migration of old DB


def test_initialize_drops_unused_columns_and_preserves_data(scratch_db):
    """旧スキーマ相当のDBへ baseline を適用すると対象列だけが落ちること。"""
    db = scratch_db
    _apply_baseline(db)
    _recreate_old_columns(db)
    _seed_old_rows(db)
    tables = list(DROPPED) + ["buy_lots"]
    counts_before = {t: _count(db, t) for t in tables}

    _reapply_baseline(db)

    for table, names in DROPPED.items():
        cols = _columns(db, table)
        for name in names:
            assert name not in cols, (
                f"移行後も削除対象カラムが残っています: {table}.{name}"
            )
    for table in tables:
        assert _count(db, table) == counts_before[table], (
            f"{table} の行数が移行で変わりました"
        )
    # 保持対象カラムの値は移行前と変わらない。
    holding = db.execute(
        "SELECT avg_price, shares FROM holdings WHERE code = '9999'"
    ).fetchone()
    assert float(holding["avg_price"]) == 800
    assert holding["shares"] == 100
    sale = db.execute(
        "SELECT buy_price, sell_price, profit, status FROM sales"
        " WHERE code = '9999'"
    ).fetchone()
    assert float(sale["buy_price"]) == 800
    assert float(sale["sell_price"]) == 1000
    assert float(sale["profit"]) == 20000
    assert sale["status"] == "約定済"
    buy = db.execute(
        "SELECT executed_date FROM buy_lots WHERE code = '9999'"
    ).fetchone()
    assert buy["executed_date"].isoformat() == "2026-01-05"
    snap = db.execute(
        "SELECT close_price, prev_close FROM daily_snapshots"
        " WHERE code = '9999'"
    ).fetchone()
    assert float(snap["close_price"]) == 1000
    assert float(snap["prev_close"]) == 990
    benefit = db.execute(
        "SELECT dividend_forecast FROM dividend_benefits"
        " WHERE code = '9999'"
    ).fetchone()
    assert float(benefit["dividend_forecast"]) == 40


def test_drop_migration_is_idempotent(scratch_db):
    """対象列を落とす移行は、繰り返し適用しても安全なこと。"""
    db = scratch_db
    _apply_baseline(db)
    _recreate_old_columns(db)
    _seed_old_rows(db)
    _reapply_baseline(db)
    _apply_baseline(db)
    for table, names in DROPPED.items():
        cols = _columns(db, table)
        for name in names:
            assert name not in cols


# ------------------------------------------------------------------- API


def _seed_broker(db, name="テスト証券"):
    # Issue #520: 手動追加は登録済み証券会社の指定が必須。
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def test_holdings_api_has_no_dropped_fields(client, db):
    _seed_stock(db)
    _seed_broker(db)
    r = client.post(
        "/api/v1/holdings",
        json={"code": "9999", "broker": "テスト証券",
              "account_type": "特定",
              "avg_price": 800, "shares": 100},
    )
    assert r.status_code == 201
    body = r.json()
    for field in ("custody_type", "lent_shares", "ordered_shares"):
        assert field not in body, f"保有API応答に {field} が残っています"


def test_holding_events_api_has_no_before_fields(client, db):
    _seed_broker(db)
    # Green（回帰防止）: イベント応答にはもともと *_before のうち
    # shares / avg_price しか含まれず、対象3件は含まれていない。
    _seed_stock(db)
    r = client.post(
        "/api/v1/holdings",
        json={"code": "9999", "broker": "テスト証券",
              "account_type": "特定",
              "avg_price": 800, "shares": 100},
    )
    assert r.status_code == 201
    holding_id = r.json()["id"]
    events = client.get(f"/api/v1/holdings/{holding_id}/events").json()
    assert events, "イベントが空です（前提条件）"
    for event in events:
        for field in ("custody_type_before", "lent_shares_before",
                      "ordered_shares_before"):
            assert field not in event


def test_sales_api_has_no_purchase_date_or_shares(client, db):
    _seed_stock(db)
    r = client.post(
        "/api/v1/sales",
        json={"code": "9999", "name": "テスト銘柄", "buy_price": 800,
              "sell_price": 1000, "sell_shares": 100,
              "executed_shares": 100, "status": "約定済"},
    )
    assert r.status_code == 201
    body = r.json()
    assert "purchase_date" not in body
    assert "shares" not in body
    # 残る項目は従来どおり返る。
    assert body["sell_shares"] == 100
    listed = client.get("/api/v1/sales").json()
    assert listed, "売りの一覧が空です（前提条件）"
    assert "purchase_date" not in listed[0]
    assert "shares" not in listed[0]


def test_buys_api_keeps_executed_date_and_shares(client, db):
    # Green（回帰防止）: 買い側の executed_date / shares は現役で、
    # sales 側の削除と取り違えて消えていないこと。
    # （buy_lots.purchase_date 自体の削除は
    # tests/test_drop_purchase_date.py が固定する。）
    _seed_stock(db)
    r = client.post(
        "/api/v1/buys",
        json={"code": "9999", "name": "テスト銘柄", "avg_price": 800,
              "shares": 100, "executed_date": "2026-11-20",
              "status": "約定済"},
    )
    assert r.status_code == 201
    body = r.json()
    assert body["shares"] == 100
    assert body["executed_date"] == "2026-11-20"


def test_dividend_benefits_api_has_no_info_updated_on(client, db):
    _seed_stock(db)
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast)"
        " VALUES ('9999', 40)"
    )
    db.commit()
    listed = client.get("/api/v1/dividend-benefits").json()
    assert listed, "配当マスタの一覧が空です（前提条件）"
    for item in listed:
        assert "info_updated_on" not in item
    one = client.get("/api/v1/dividend-benefits/9999")
    assert one.status_code == 200
    assert "info_updated_on" not in one.json()


# ----------------------------------------------------------------- import


def test_import_fields_exclude_dropped_items():
    for field in ("custody_type", "lent_shares", "ordered_shares"):
        assert field not in IMPORT_FIELDS, (
            f"インポートの対応付け候補に {field} が残っています"
        )
    # 残る項目は従来どおり候補に含まれる。
    for field in ("code", "account_type", "avg_price", "shares"):
        assert field in IMPORT_FIELDS


def test_dashboard_import_form_has_no_dropped_mapping_inputs(client, db):
    seed_settings(db)
    html = client.get("/").text
    for name in ("lent_shares_col", "ordered_shares_col",
                 "custody_type_col"):
        assert f'name="{name}"' not in html, (
            f"インポートフォームに {name} が残っています"
        )
    assert 'name="shares_col"' in html


def test_import_without_dropped_mappings_still_works(client, db):
    # Green（回帰防止）: 対象項目を含まない対応付けでのインポートは
    # 従来どおり動く。
    _seed_stock(db)
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s) ON CONFLICT DO NOTHING",
        ("テスト証券",),
    )
    db.commit()
    csv = "コード,株数,平均取得単価\n9999,100,800\n".encode("utf-8")
    r = client.post(
        "/api/v1/holdings/import",
        files={"file": ("holdings.csv", csv, "text/csv")},
        data={"code_col": "コード", "shares_col": "株数",
              "avg_price_col": "平均取得単価",
              "broker": "テスト証券"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["baselines"] == 1
    assert body["failed"] == 0


# ------------------------------------------------------------ source scan


# スキャン対象のカラム名。他テーブルと名前が重なるもの
# （purchase_date、shares、prev_close、source、captured_at、
# updated_at）は誤検出を避けるため含めず、スキーマとAPIのテストで
# 担保する。ここに挙げた7件は削除対象テーブルでしか使われない名前。
_SCAN_NAMES = (
    "custody_type", "lent_shares", "ordered_shares",
    "custody_type_before", "lent_shares_before",
    "ordered_shares_before", "info_updated_on",
)

# 移行コード（DROP COLUMN）の置き場所は Alembic の baseline
# マイグレーション（web/migrations/）に移り、web/app の外にある
# ため、このスキャン（web/app 配下）の対象外になった。web/app 内に
# 除外すべきファイルは無く、全ファイルに通常経路の残りがないことを
# ここで固定する。
_SCAN_EXCLUDED_FILES = set()


def test_app_source_has_no_dropped_column_names():
    suffixes = {".py", ".html", ".sql", ".css", ".js"}
    patterns = {
        name: re.compile(r"\b" + re.escape(name) + r"\b")
        for name in _SCAN_NAMES
    }
    offenders = []
    for path in sorted(APP_DIR.rglob("*")):
        if "__pycache__" in path.parts or path.suffix not in suffixes:
            continue
        if path.name in _SCAN_EXCLUDED_FILES:
            continue
        text = path.read_text(encoding="utf-8")
        for name, pattern in patterns.items():
            if pattern.search(text):
                offenders.append(f"{path.relative_to(APP_DIR)}: {name}")
    assert not offenders, (
        "削除対象カラム名がソースに残っています: "
        + ", ".join(offenders)
    )


# ------------------------------------------- 2026-12-20 追加の削除対象2列
#
# カラム棚卸しの判断待ちから、ろじさんが2026-12-20に削除を決めた2列。
# 他の削除候補には触らない。
#
# 削除対象:
# - ai_connections.base_instruction（全行NULL。接続ごとのプロンプト
#   廃止済みで、読み書きは無い）
# - stocks.industry_fetched_on（業種反映時の出典基準日の書き込みのみ
#   jquants_apply.py に残り、読み取りは無い）
#
# 残すもの（取り違え防止）:
# - ai_consultations.base_instruction（実際に使った固定 system の
#   控え。現役で、接続側の削除と取り違えて消さない）
# - ai_connections.max_tool_rounds、stocks.industry など周辺の列
#
# 移行の形（仕様）: 本体DBは Alembic の新規リビジョン0030
# （現行最新0029の次）で DROP COLUMN IF EXISTS する。baseline
# 0001は触らない。downgrade では列だけが空で戻り、値は復元しない。
# data-dictionary 等の文書追随も実装範囲。
#
# 業種の反映そのもの（stocks.name / market / industry の更新）が
# 列削除後も動くことは、既存の tests/test_jquants_unify_502.py と
# tests/test_quotation_master_502.py が新しいスキーマに対して通る
# ことで担保される。書き込みが旧カラムを参照したままなら、そちらが
# SQLエラーで失敗する。
#
# Red / Green の区別（実装前の現行コードに対する結果）:
# - Red: 新規スキーマに2列が無いこと、0029時点のDBへ upgrade すると
#   2列だけが落ちて行と保持列の値が残ること（downgrade で列だけが
#   空で戻ることも含む）、リビジョン0030が存在すること、
#   web/app に industry_fetched_on が残っていないこと、
#   data-dictionary の該当節に2列の行が無いこと。
# - Green（回帰防止）: 2列が既に無いDBへの upgrade が安全なこと
#   （実装後は DROP COLUMN IF EXISTS の担保になる）、
#   web/app の base_instruction 参照が ai_consultations の控えへの
#   書き込みだけであること。

_DROPPED_20261220 = {
    "ai_connections": ("base_instruction",),
    "stocks": ("industry_fetched_on",),
}

_KEPT_20261220 = {
    "ai_connections": ("name", "endpoint", "model", "max_tool_rounds"),
    "ai_consultations": ("base_instruction", "max_tool_rounds"),
    "stocks": ("code", "name", "market", "industry"),
}

_REPO_ROOT_20261220 = Path(__file__).resolve().parent.parent


def _run_alembic_20261220(dbname, *args):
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


def _assert_dropped_20261220(conn):
    for table, names in _DROPPED_20261220.items():
        cols = _columns(conn, table)
        for name in names:
            assert name not in cols, (
                f"削除対象カラムが残っています: {table}.{name}"
            )
    for table, names in _KEPT_20261220.items():
        cols = _columns(conn, table)
        for name in names:
            assert name in cols, (
                f"保持対象カラムがありません: {table}.{name}"
            )


def test_fresh_schema_has_no_dropped_columns_20261220(scratch_db):
    """新規DB（upgrade head）に対象2列がなく、保持列はあること。"""
    _apply_baseline(scratch_db)
    _assert_dropped_20261220(scratch_db)


def test_migration_0030_drops_two_columns_and_preserves_rows(scratch_db):
    """0029時点のDBを upgrade すると対象2列だけが落ちること。

    行そのものと保持列の値（stocks.industry、
    ai_connections.max_tool_rounds、ai_consultations の
    base_instruction の控え）は残る。downgrade では列だけが
    空で戻り、削除前の値は復元しない。
    """
    db = scratch_db
    _run_alembic_20261220(db.info.dbname, "upgrade",
                          "0029_current_price_index")
    db.execute(
        "INSERT INTO stocks(code, name, market, industry,"
        " industry_fetched_on)"
        " VALUES ('9999', 'テスト銘柄', '東証', '情報・通信業',"
        " '2026-12-18')"
    )
    db.execute(
        "INSERT INTO ai_connections(name, endpoint, model,"
        " base_instruction, max_tool_rounds)"
        " VALUES ('既存接続', 'https://ai.example.test/v1',"
        " 'fake-model-1', '旧い接続ごとの指示', 7)"
    )
    db.execute(
        "INSERT INTO ai_consultations(code, status, base_instruction)"
        " VALUES ('9999', 'succeeded', '固定systemの控え')"
    )
    db.commit()

    run_alembic_upgrade(scratch_db_url(db.info.dbname))

    _assert_dropped_20261220(db)
    stock = db.execute(
        "SELECT name, market, industry FROM stocks WHERE code = '9999'"
    ).fetchone()
    assert stock["name"] == "テスト銘柄"
    assert stock["industry"] == "情報・通信業"
    connection = db.execute(
        "SELECT name, model, max_tool_rounds FROM ai_connections"
    ).fetchone()
    assert connection["name"] == "既存接続"
    assert connection["max_tool_rounds"] == 7
    consultation = db.execute(
        "SELECT base_instruction FROM ai_consultations"
    ).fetchone()
    assert consultation["base_instruction"] == "固定systemの控え"

    # downgrade では列だけが空で戻る（値は復元しない）。
    # 直前の SELECT のトランザクションが共有ロックを保持した
    # ままだと ALTER TABLE が待たされるため、先に確定する。
    db.commit()
    _run_alembic_20261220(db.info.dbname, "downgrade",
                          "0029_current_price_index")
    for table, names in _DROPPED_20261220.items():
        cols = _columns(db, table)
        for name in names:
            assert name in cols, (
                f"downgrade で列が戻っていません: {table}.{name}"
            )
    stock = db.execute(
        "SELECT industry, industry_fetched_on FROM stocks"
        " WHERE code = '9999'"
    ).fetchone()
    assert stock["industry"] == "情報・通信業"
    assert stock["industry_fetched_on"] is None
    connection = db.execute(
        "SELECT base_instruction, max_tool_rounds FROM ai_connections"
    ).fetchone()
    assert connection["base_instruction"] is None
    assert connection["max_tool_rounds"] == 7


def test_migration_0030_tolerates_columns_already_dropped(scratch_db):
    """対象2列が既に無いDBへ upgrade しても安全なこと。

    DROP COLUMN IF EXISTS の担保（実装前は head が0029のため
    そのまま通る回帰防止）。
    """
    db = scratch_db
    _run_alembic_20261220(db.info.dbname, "upgrade",
                          "0029_current_price_index")
    db.execute(
        "ALTER TABLE ai_connections DROP COLUMN base_instruction"
    )
    db.execute(
        "ALTER TABLE stocks DROP COLUMN industry_fetched_on"
    )
    db.commit()

    run_alembic_upgrade(scratch_db_url(db.info.dbname))

    _assert_dropped_20261220(db)


def test_revision_0030_drops_only_the_two_columns():
    """リビジョン0030が0029の次にあり、対象2列だけを落とすこと。

    baseline 0001は履歴として触らない（industry_fetched_on を
    足す記述が残り、削除は0030側で行う）。
    """
    versions = _REPO_ROOT_20261220 / "web" / "migrations" / "versions"
    files = sorted(versions.glob("0030_*.py"))
    assert len(files) == 1, (
        f"0030のリビジョンファイルが1件ではありません: {files}"
    )
    text = files[0].read_text(encoding="utf-8")
    revision = re.search(r'^revision\s*=\s*"([^"]+)"', text, re.M)
    assert revision and revision.group(1).startswith("0030"), (
        "0030のリビジョンIDが読めません"
    )
    down = re.search(r'^down_revision\s*=\s*"([^"]+)"', text, re.M)
    assert down and down.group(1) == "0029_current_price_index", (
        "0030の down_revision は 0029_current_price_index でなければ"
        "なりません"
    )
    assert "DROP COLUMN IF EXISTS" in text
    for table, names in _DROPPED_20261220.items():
        assert table in text, f"0030に {table} がありません"
        for name in names:
            assert name in text, f"0030に {name} がありません"
    # 明示形の DROP COLUMN は対象2列以外を指さない
    # （他の削除候補には触らない）。
    explicit = set(re.findall(r"DROP COLUMN IF EXISTS\s+(\w+)", text))
    assert explicit <= {"base_instruction", "industry_fetched_on"}, (
        f"0030が対象外の列も落としています: {sorted(explicit)}"
    )
    baseline = (versions / "0001_baseline.py").read_text(
        encoding="utf-8")
    assert "industry_fetched_on" in baseline, (
        "baseline 0001が書き換えられています（履歴は触らない）"
    )


def _app_source_files_20261220():
    suffixes = {".py", ".html", ".sql", ".css", ".js"}
    for path in sorted(APP_DIR.rglob("*")):
        if "__pycache__" in path.parts or path.suffix not in suffixes:
            continue
        yield path


def test_app_source_has_no_industry_fetched_on():
    """業種反映の書き込みコードが削除対象列を参照しないこと。"""
    pattern = re.compile(r"\bindustry_fetched_on\b")
    offenders = [
        str(path.relative_to(APP_DIR))
        for path in _app_source_files_20261220()
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "industry_fetched_on がソースに残っています: "
        + ", ".join(offenders)
    )


def test_app_source_base_instruction_is_only_consultations_snapshot():
    """base_instruction 参照は相談側の控えへの書き込みだけなこと。

    ai_consultations.base_instruction は現役のため名前だけでは
    判定できない。出現箇所の直前に ai_consultations への
    書き込み文脈があるものだけを許し、ai_connections 側の
    読み書き（SELECT / INSERT / UPDATE / フォーム項目など）が
    残っていないことを固定する（現行でも満たされる回帰防止）。
    """
    pattern = re.compile(r"\bbase_instruction\b")
    offenders = []
    for path in _app_source_files_20261220():
        text = path.read_text(encoding="utf-8")
        for match in pattern.finditer(text):
            window = text[max(0, match.start() - 300):match.start()]
            if "ai_consultations" not in window:
                offenders.append(
                    f"{path.relative_to(APP_DIR)}:"
                    f"{text.count(chr(10), 0, match.start()) + 1}"
                )
    assert not offenders, (
        "ai_consultations の控え以外で base_instruction を"
        "参照しています: " + ", ".join(offenders)
    )


def _dictionary_section_20261220(text, table):
    match = re.search(
        rf"^### {re.escape(table)}(?:（|\s|$)(.*?)(?=^### |\Z)",
        text, re.M | re.S,
    )
    assert match, f"data-dictionary に {table} の節がありません"
    return match.group(1)


def test_data_dictionary_has_no_dropped_columns_20261220():
    """data-dictionary の該当節から対象2列の行が消えていること。

    ai_consultations 節の base_instruction の行は残る。
    """
    text = (_REPO_ROOT_20261220 / "docs" / "data-dictionary.md"
            ).read_text(encoding="utf-8")
    stocks = _dictionary_section_20261220(text, "stocks")
    assert "| `industry_fetched_on` |" not in stocks
    assert "| `industry` |" in stocks
    connections = _dictionary_section_20261220(text, "ai_connections")
    assert "| `base_instruction` |" not in connections
    assert "| `max_tool_rounds` |" in connections
    consultations = _dictionary_section_20261220(
        text, "ai_consultations")
    assert "| `base_instruction` |" in consultations
