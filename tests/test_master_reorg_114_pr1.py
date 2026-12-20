"""Issue #114 PR1「テーブルの再編」: 配当・優待マスタ再編の仕様テスト。

仕様の正典は Issue #114 の最新コメント（2026-12-04 仕様確定）と
PR1 の範囲（判断データの移行と保有株一覧での表示・編集、優待
テーブルの新設と移行、マスタのメンバー規則、フィルタ）。

確定事項（テストと実装で共有）:
- 判断テーブル: stock_judgments（code 主キー、judgment_on date、
  judgment_note text、policy text、funding_target boolean）
- 優待テーブル: benefits（code 主キー、benefit_status text =
  未設定／なし／あり／廃止、benefit_value numeric、benefit_desc
  text、shareholder_no text、deadline_1／deadline_2 date、
  delivery_waiting boolean、handling_status text（旧
  benefit_memos.status の改名）、form_arrival_1／form_arrival_2
  date、item_arrival_1／item_arrival_2 date）
- スキーマ変更は Alembic リビジョン 0004
  （web/migrations/versions/、down_revision は 0003）。

振る舞いの要点:
1. 判断データ（judgment_on／judgment_note／policy／
   funding_target）は dividend_benefits から stock_judgments へ
   移し、保有株一覧（ダッシュボード）で表示・編集する。マスタの
   表示・更新 API は判断項目を扱わない（応答に含めず、送られても
   保存しない）。優待項目（benefit_value／benefit_desc）は
   マスタ表示・更新の対象のままだが、保存先は benefits。
2. benefits を新設し benefit_memos を統合廃止する。移行時の
   benefit_status 初期値: 現行推定（benefit_value > 0 または
   benefit_desc が空でない）で「あり」、それ以外は「未設定」。
3. メンバー規則: 「保有株なら配当・優待マスタに乗る」。保有に
   なった銘柄に行が無ければ作る。全部売った銘柄の行は消さない。
   既存行は削除しない。購入候補だけの銘柄には行を作らない。
   取得経路で候補についてマスタの配当を参照していた箇所は候補側
   （daily_snapshots）へ移し、候補の配当変化の検出・記録
   （dividend_changes）が従来どおり働く。
4. マスタ画面の上部フィルタ（配当あり／優待あり／保有中のみ）で
   一覧が絞れる。
5. 優待メモ・期限アラートの対象は benefits の benefit_status が
   「あり」＋「廃止」かつ保有中。移行直後の表示対象は現行ルール
   （金額 > 0 または内容あり、かつ保有中）と一致する。銘柄名は
   stocks から引く。

仕様に無い点は発明せず、次はテスト側の契約として docstring に
明記して実装担当へ申し送る（実装はこの契約に合わせること）:
- 判断の編集 API は新規に PUT /api/v1/stock-judgments/{code}
  とする（既存の /api/v1/dividend-benefits・/api/v1/benefit-memos
  の命名に倣い、リソース名 = テーブル名）。部分更新（送られた
  項目だけ更新）と、行が無い場合の作成（upsert）を許す。
  応答は judgment_on／judgment_note／policy／funding_target を
  含む。stocks に無い銘柄は 404。
- マスタ画面フィルタは #252 でクライアント側の即時絞り込みに
  統一され、サーバ側のクエリパラメータ dividend_only=1／
  benefit_only=1／held_only=1 の絞り込みは廃止された（/master は
  常に全行を返す。条件の定義自体は従来どおりで、値は真と
  みなせる場合
  のみ有効）。画面上部に同名のフィルタ操作部と「配当あり／
  優待あり／保有中のみ」のラベルを置く。「優待あり」は
  benefit_status = 'あり' を指す。
- 優待メモ API（/api/v1/benefit-memos）の応答項目名は従来どおり
  status を維持しても、handling_status へ改名してもよい
  （テストはどちらでも読める形にしてある）。DB 列は
  handling_status で固定。

時刻: 取得系は conftest.freeze_fetch_time で固定し、期限
アラートのサービス判定は today を明示して固定する。画面側の
期限アラートは既存テスト（test_benefit_deadline_alert.py）の
流儀で当日からの相対日付で組み立てる（実装も同じ当日を読む
ため決定的）。実ネットワークは使わない（Yahoo はフェイク）。
"""
import asyncio
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from conftest import (
    ALEMBIC_INI,
    DB_AVAILABLE,
    FROZEN_FETCH_TIME,
    TEST_DB_URL,
    WEB_DIR,
    freeze_fetch_time,
    scratch_db_url,
    seed_settings,
)
from test_fetch import make_fake_client

from app import main
from app.config import JST

REPO_ROOT = Path(__file__).resolve().parent.parent
VERSIONS_DIR = REPO_ROOT / "web" / "migrations" / "versions"
PREV_REVISION = "0003_remove_monthly_target"

JUDGMENT_FIELDS = ("judgment_on", "judgment_note", "policy",
                   "funding_target")
BENEFIT_COLUMNS = {
    "code", "benefit_status", "benefit_value", "benefit_desc",
    "shareholder_no", "deadline_1", "deadline_2", "delivery_waiting",
    "handling_status", "form_arrival_1", "form_arrival_2",
    "item_arrival_1", "item_arrival_2",
}
JUDGMENT_COLUMNS = {"code", "judgment_on", "judgment_note",
                    "policy", "funding_target"}


# ---------------------------------------------------------------- helpers


def _first(row, key):
    # db フィクスチャ（dict_row）と scratch（タプル行）の両対応。
    return row[key] if isinstance(row, dict) else row[0]


def _tables(conn):
    return {
        _first(row, "table_name")
        for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'"
        ).fetchall()
    }


def _columns(conn, table):
    return {
        _first(row, "column_name")
        for row in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        ).fetchall()
    }


def _require_new_tables(db, *names):
    missing = [n for n in names if n not in _tables(db)]
    assert not missing, (
        f"新テーブルがありません: {missing}"
        "（リビジョン 0004 で作成されるはずのテーブルです）"
    )
    for name in names:
        db.execute(f'TRUNCATE "{name}" CASCADE')
    db.commit()


def _seed_stock(db, code, name):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        (code, name),
    )
    db.commit()


def _seed_holding_row(db, code, shares=100):
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', 800, %s)",
        (code, shares),
    )
    db.commit()


def _seed_master_row(db, code, dividend=40):
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES (%s, %s, %s)",
        (code, dividend, dividend),
    )
    db.commit()


def _seed_benefit(db, code, status="あり", value=5000,
                  desc="自社製品詰め合わせ", **memo):
    cols = ["code", "benefit_status", "benefit_value", "benefit_desc"]
    vals = [code, status, value, desc]
    for key, val in memo.items():
        cols.append(key)
        vals.append(val)
    db.execute(
        f"INSERT INTO benefits({', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * len(cols))})",
        tuple(vals),
    )
    db.commit()


def _seed_judgment(db, code, **fields):
    cols = ["code"] + list(fields)
    db.execute(
        f"INSERT INTO stock_judgments({', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * len(cols))})",
        (code, *fields.values()),
    )
    db.commit()


def _master_count(db, code):
    return db.execute(
        "SELECT count(*) c FROM dividend_benefits WHERE code = %s",
        (code,),
    ).fetchone()["c"]


def _memo_status(row):
    """優待メモ応答の対応状態（status / handling_status どちらでも）。"""
    if "handling_status" in row:
        return row["handling_status"]
    return row.get("status")


# ============================================================ migration
# tests/test_migrations.py の流儀: 使い捨て DB に旧リビジョンまで
# 適用して旧データを入れ、upgrade head で移行を検証する。


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_mig114_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _run_alembic(db_url, target):
    env = dict(os.environ, DATABASE_URL=db_url)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI),
         "upgrade", target],
        cwd=WEB_DIR, env=env, capture_output=True, text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        f"alembic upgrade {target} が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )


def _revision_0004():
    files = sorted(VERSIONS_DIR.glob("0004_*.py"))
    assert len(files) == 1, (
        f"リビジョン 0004 のファイルがちょうど1つ必要です: {files}"
    )
    text = files[0].read_text(encoding="utf-8")
    rev = re.search(r'^revision\s*=\s*"([^"]+)"', text, re.M)
    down = re.search(r'^down_revision\s*=\s*"([^"]+)"', text, re.M)
    assert rev and down, "revision / down_revision が読めません"
    return rev.group(1), down.group(1)


def test_revision_0004_chained_from_0003():
    revision, down_revision = _revision_0004()
    assert revision.startswith("0004")
    assert down_revision == PREV_REVISION


# 旧データの代表ケース（判断あり・優待あり・メモあり・メモのみ等）
_OLD_MASTER = [
    # code, dividend, benefit_value, benefit_desc, judgment_on,
    # judgment_note, policy, funding_target
    ("1001", 40, 5000, "詰め合わせ", "2026-03-15",
     "継続保有の判断", "配当・優待", True),
    ("1002", 30, 0, None, None, None, None, None),
    ("1003", 20, 0, "カタログギフト", None, "優待目的で保有", None, None),
    ("1004", 10, 3000, "", "2026-02-01", None, None, False),
    ("1005", 0, 0, "", None, None, None, None),
]
_OLD_MEMOS = [
    # code, shareholder_no, deadline_1, deadline_2, delivery_waiting,
    # status, form_arrival_1, form_arrival_2, item_arrival_1, item_arrival_2
    ("1001", "000123456", "2027-04-30", "2027-10-31", True,
     "カタログ選び", "2026-05-11", "2026-10-19",
     "2026-06-01", "2026-11-20"),
    ("1003", None, "2027-05-31", None, False,
     "申込済み", None, None, None, None),
    ("1006", "999", "2027-01-15", None, False,
     "期限確認中", None, None, None, None),
]
_HELD_CODES = ("1001", "1002", "1003", "1005")


def _seed_old_db(conn):
    _run_alembic(scratch_db_url(conn.info.dbname), PREV_REVISION)
    for code in ("1001", "1002", "1003", "1004", "1005", "1006"):
        conn.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')",
            (code, f"銘柄{code}"),
        )
    for code in _HELD_CODES:
        conn.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, '特定', 800, 100)",
            (code,),
        )
    for row in _OLD_MASTER:
        conn.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto, benefit_value, benefit_desc, judgment_on,"
            " judgment_note, policy, funding_target)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (row[0], row[1], row[1], row[2], row[3], row[4], row[5],
             row[6], row[7]),
        )
    for row in _OLD_MEMOS:
        conn.execute(
            "INSERT INTO benefit_memos(code, shareholder_no,"
            " deadline_1, deadline_2, delivery_waiting, status,"
            " form_arrival_1, form_arrival_2, item_arrival_1,"
            " item_arrival_2)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            row,
        )
    conn.commit()


def _upgrade_old_db(conn):
    _seed_old_db(conn)
    _run_alembic(scratch_db_url(conn.info.dbname), "head")


def test_migration_creates_new_tables_and_drops_old(scratch_db):
    _upgrade_old_db(scratch_db)
    tables = _tables(scratch_db)
    assert "stock_judgments" in tables
    assert "benefits" in tables
    assert "benefit_memos" not in tables, "benefit_memos が残っています"
    # dividend_benefits から判断列と優待列が無くなる。
    cols = _columns(scratch_db, "dividend_benefits")
    for dropped in JUDGMENT_FIELDS + ("benefit_value", "benefit_desc"):
        assert dropped not in cols, f"dividend_benefits.{dropped} が残っています"
    for kept in ("code", "dividend_forecast", "dividend_auto",
                 "created_on"):
        assert kept in cols, f"dividend_benefits.{kept} がありません"
    # 配当データ自体は全件残る。
    rows = {
        r[0]: r[1]
        for r in scratch_db.execute(
            "SELECT code, dividend_forecast FROM dividend_benefits"
        ).fetchall()
    }
    assert rows == {r[0]: r[1] for r in _OLD_MASTER}
    # 新テーブルの列（確定した命名どおり）。
    assert JUDGMENT_COLUMNS <= _columns(scratch_db, "stock_judgments")
    assert BENEFIT_COLUMNS <= _columns(scratch_db, "benefits")


def test_migration_moves_judgments(scratch_db):
    _upgrade_old_db(scratch_db)
    rows = {
        r[0]: r[1:]
        for r in scratch_db.execute(
            "SELECT code, judgment_on, judgment_note, policy,"
            " funding_target FROM stock_judgments"
        ).fetchall()
    }
    # 判断項目に値がある銘柄は、その値がそのまま移る。
    assert rows["1001"][0].isoformat() == "2026-03-15"
    assert rows["1001"][1] == "継続保有の判断"
    assert rows["1001"][2] == "配当・優待"
    assert rows["1001"][3] is True
    assert rows["1003"][1] == "優待目的で保有"
    assert rows["1003"][0] is None and rows["1003"][2] is None
    assert rows["1004"][0].isoformat() == "2026-02-01"
    assert rows["1004"][3] is False  # False も値として移る
    # 判断項目がすべて空の銘柄に、値のある行は作られない。
    for code in ("1002", "1005"):
        if code in rows:
            assert all(v is None for v in rows[code]), code


def test_migration_moves_benefits_and_memos(scratch_db):
    _upgrade_old_db(scratch_db)
    rows = {
        r[0]: r
        for r in scratch_db.execute(
            "SELECT code, benefit_status, benefit_value, benefit_desc,"
            " shareholder_no, deadline_1, deadline_2, delivery_waiting,"
            " handling_status, form_arrival_1, form_arrival_2,"
            " item_arrival_1, item_arrival_2 FROM benefits"
        ).fetchall()
    }
    # マスタの全銘柄＋メモのみの銘柄（1006）が残る（行数の一致:
    # benefit_memos の全行が benefits に残る）。
    assert set(rows) == {"1001", "1002", "1003", "1004", "1005", "1006"}
    # ステータス初期値: 推定で優待あり -> あり、それ以外 -> 未設定。
    assert rows["1001"][1] == "あり"   # 金額 > 0
    assert rows["1002"][1] == "未設定"  # 金額 0・内容なし
    assert rows["1003"][1] == "あり"   # 内容のみ
    assert rows["1004"][1] == "あり"   # 金額 > 0（内容は空文字）
    assert rows["1005"][1] == "未設定"  # 金額 0・内容は空文字
    assert rows["1006"][1] == "未設定"  # メモのみ
    # 優待の金額・内容が移る。
    assert float(rows["1001"][2]) == 5000.0
    assert rows["1001"][3] == "詰め合わせ"
    assert rows["1003"][3] == "カタログギフト"
    # メモの全項目が移る（status は handling_status へ改名）。
    r = rows["1001"]
    assert r[4] == "000123456"
    assert r[5].isoformat() == "2027-04-30"
    assert r[6].isoformat() == "2027-10-31"
    assert r[7] is True
    assert r[8] == "カタログ選び"
    assert r[9].isoformat() == "2026-05-11"
    assert r[10].isoformat() == "2026-10-19"
    assert r[11].isoformat() == "2026-06-01"
    assert r[12].isoformat() == "2026-11-20"
    assert rows["1003"][8] == "申込済み"
    assert rows["1003"][5].isoformat() == "2027-05-31"
    assert rows["1006"][4] == "999"
    assert rows["1006"][8] == "期限確認中"


def test_migration_memo_targets_match_old_rule(scratch_db):
    _upgrade_old_db(scratch_db)
    # 移行直後の優待メモ表示対象が現行ルール（金額 > 0 または
    # 内容あり、かつ保有中 = {1001, 1003}）と一致すること。
    # 銘柄名は stocks から引く。
    conn = psycopg.connect(
        _conninfo(scratch_db.info.dbname), row_factory=dict_row
    )
    try:
        from app.core.benefits import (
            benefit_deadline_alerts,
            list_benefit_memo_rows,
        )

        rows = list_benefit_memo_rows(conn)
        assert {r["code"] for r in rows} == {"1001", "1003"}
        by_code = {r["code"]: r for r in rows}
        assert by_code["1001"]["name"] == "銘柄1001"
        assert by_code["1001"]["shareholder_no"] == "000123456"
        # 期限アラートも同じ対象で判定される（today を固定）。
        alerts = benefit_deadline_alerts(
            conn, 30, today=date(2027, 5, 2)
        )
        assert {a["code"] for a in alerts} == {"1001", "1003"}
        assert all(a["name"].startswith("銘柄") for a in alerts)
    finally:
        conn.close()


def test_migration_upgrade_head_is_idempotent(scratch_db):
    _upgrade_old_db(scratch_db)
    _run_alembic(scratch_db_url(scratch_db.info.dbname), "head")
    assert scratch_db.execute(
        "SELECT count(*) FROM benefits"
    ).fetchone()[0] == 6
    assert scratch_db.execute(
        "SELECT count(*) FROM dividend_benefits"
    ).fetchone()[0] == 5


# ======================================================= 1. 判断データ


def test_dashboard_shows_judgment_from_stock_judgments(client, db):
    _require_new_tables(db, "stock_judgments", "benefits")
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_holding_row(db, "9999")
    _seed_master_row(db, "9999")
    _seed_judgment(
        db, "9999", judgment_on="2026-03-15",
        judgment_note="判断テーブルのメモ", policy="配当・優待",
        funding_target=True,
    )
    # 買付ロットの方針より判断テーブルの方針が優先される。
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, policy,"
        " executed_date, account_type, status)"
        " VALUES ('9999', 'テスト銘柄', 800, 100, '値上がり',"
        " '2026-01-01', '特定', '約定済')"
    )
    db.commit()
    seed_settings(db)
    page = client.get("/").text
    assert "判断テーブルのメモ" in page
    assert '<td class="nowrap">配当・優待</td>' in page
    assert "2026-03-15" in page


def test_stock_judgments_api_roundtrip(client, db):
    _require_new_tables(db, "stock_judgments")
    _seed_stock(db, "9999", "テスト銘柄")
    doc = client.get("/openapi.json").json()
    assert "/api/v1/stock-judgments/{code}" in doc["paths"]
    assert "put" in doc["paths"]["/api/v1/stock-judgments/{code}"]
    # 行が無い銘柄への PUT で作成される（upsert）。
    # judgment_on は手入力を廃止したためリクエストの値は無視され、
    # 値のある判断の初回保存で当日（JST）になる。
    today = datetime.now(JST).date()
    r = client.put(
        "/api/v1/stock-judgments/9999",
        json={"judgment_on": "2026-03-15", "judgment_note": "継続保有",
              "policy": "配当・優待", "funding_target": True},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["judgment_on"] == today.isoformat()
    assert body["judgment_note"] == "継続保有"
    assert body["policy"] == "配当・優待"
    assert body["funding_target"] is True
    row = db.execute(
        "SELECT * FROM stock_judgments WHERE code = '9999'"
    ).fetchone()
    assert row["judgment_on"] == today
    assert row["judgment_note"] == "継続保有"
    # 部分更新: 送った項目だけ変わり、他は保持される。判断日は
    # 過去に戻してから送ると、メモの変化で当日へ更新される。
    db.execute(
        "UPDATE stock_judgments SET judgment_on = DATE '2026-03-15'"
        " WHERE code = '9999'"
    )
    db.commit()
    r = client.put(
        "/api/v1/stock-judgments/9999", json={"judgment_note": "見直し中"}
    )
    assert r.status_code == 200
    row = db.execute(
        "SELECT * FROM stock_judgments WHERE code = '9999'"
    ).fetchone()
    assert row["judgment_note"] == "見直し中"
    assert row["judgment_on"] == today
    assert row["policy"] == "配当・優待"
    assert row["funding_target"] is True


def test_stock_judgments_api_unknown_code_is_404(client, db):
    _require_new_tables(db, "stock_judgments")
    r = client.put(
        "/api/v1/stock-judgments/0000", json={"judgment_note": "対象なし"}
    )
    assert r.status_code == 404
    assert db.execute(
        "SELECT count(*) c FROM stock_judgments WHERE code = '0000'"
    ).fetchone()["c"] == 0


def test_master_api_does_not_expose_judgment(client, db):
    _require_new_tables(db, "stock_judgments", "benefits")
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_master_row(db, "9999")
    _seed_judgment(
        db, "9999", judgment_on="2026-03-15",
        judgment_note="マスタに出さないメモ", policy="配当・優待",
        funding_target=True,
    )
    body = client.get("/api/v1/dividend-benefits/9999").json()
    for field in JUDGMENT_FIELDS:
        assert field not in body, f"マスタ API の応答に {field} が含まれます"
    listed = client.get("/api/v1/dividend-benefits").json()
    assert listed and all(
        field not in row for row in listed for field in JUDGMENT_FIELDS
    )


def test_master_update_ignores_judgment_fields(client, db):
    _require_new_tables(db, "stock_judgments", "benefits")
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_master_row(db, "9999")
    _seed_benefit(db, "9999")
    r = client.put(
        "/api/v1/dividend-benefits/9999",
        json={"benefit_value": 6000, "judgment_on": "2026-03-15",
              "judgment_note": "マスタ経由の判断", "policy": "値上がり",
              "funding_target": True},
    )
    assert r.status_code == 200, r.text
    for field in JUDGMENT_FIELDS:
        assert field not in r.json()
    # 判断項目はマスタ更新では保存されない（stock_judgments に
    # 行が作られない）。
    assert db.execute(
        "SELECT count(*) c FROM stock_judgments WHERE code = '9999'"
    ).fetchone()["c"] == 0


def test_master_page_does_not_show_judgment(client, db):
    _require_new_tables(db, "stock_judgments", "benefits")
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_master_row(db, "9999")
    _seed_benefit(db, "9999")
    _seed_judgment(
        db, "9999", judgment_on="2026-03-15",
        judgment_note="マスタに出さないメモ", policy="配当・優待",
        funding_target=True,
    )
    page = client.get("/master").text
    assert "マスタに出さないメモ" not in page
    assert "判断日" not in page
    assert "判断メモ" not in page
    assert "2026-03-15" not in page


def test_master_benefit_fields_come_from_benefits(client, db):
    _require_new_tables(db, "benefits")
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_master_row(db, "9999")
    _seed_benefit(db, "9999", value=5000, desc="優待テーブルの内容")
    body = client.get("/api/v1/dividend-benefits/9999").json()
    assert body["benefit_value"] == 5000.0
    assert body["benefit_desc"] == "優待テーブルの内容"
    page = client.get("/master").text
    assert "優待テーブルの内容" in page


def test_master_update_writes_benefit_fields_to_benefits(client, db):
    _require_new_tables(db, "benefits")
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_master_row(db, "9999")
    _seed_benefit(db, "9999", value=5000, desc="旧内容")
    r = client.put(
        "/api/v1/dividend-benefits/9999",
        json={"benefit_value": 7000, "benefit_desc": "新内容"},
    )
    assert r.status_code == 200, r.text
    row = db.execute(
        "SELECT * FROM benefits WHERE code = '9999'"
    ).fetchone()
    assert float(row["benefit_value"]) == 7000.0
    assert row["benefit_desc"] == "新内容"


# ======================================================= 3. メンバー規則


def _seed_broker(db, name="テスト証券"):
    # Issue #520: 手動追加は登録済み証券会社の指定が必須。
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def test_holding_create_creates_master_row(client, db):
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_broker(db)
    assert _master_count(db, "9999") == 0
    r = client.post(
        "/api/v1/holdings",
        json={"code": "9999", "broker": "テスト証券",
              "account_type": "特定",
              "avg_price": 800, "shares": 100},
    )
    assert r.status_code == 201, r.text
    assert _master_count(db, "9999") == 1, (
        "保有になった銘柄のマスタ行が作られていません"
    )


def test_holding_create_keeps_existing_master_row(client, db):
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_broker(db)
    _seed_master_row(db, "9999", dividend=40)
    r = client.post(
        "/api/v1/holdings",
        json={"code": "9999", "broker": "テスト証券",
              "account_type": "特定",
              "avg_price": 800, "shares": 100},
    )
    assert r.status_code == 201, r.text
    assert _master_count(db, "9999") == 1
    row = db.execute(
        "SELECT * FROM dividend_benefits WHERE code = '9999'"
    ).fetchone()
    assert float(row["dividend_forecast"]) == 40.0


def test_sold_all_keeps_master_row(client, db):
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_holding_row(db, "9999")
    _seed_master_row(db, "9999")
    holding_id = db.execute(
        "SELECT id FROM holdings WHERE code = '9999'"
    ).fetchone()["id"]
    r = client.post(
        f"/api/v1/holdings/{holding_id}/align",
        json={"shares": 0, "avg_price": None},
    )
    assert r.status_code == 204, r.text
    assert db.execute(
        "SELECT count(*) c FROM holdings WHERE code = '9999'"
    ).fetchone()["c"] == 0
    assert _master_count(db, "9999") == 1, (
        "全部売った銘柄のマスタ行が消えています"
    )


def test_candidate_registration_creates_no_master_row(client, db,
                                                      monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201, r.text
    assert _master_count(db, "7777") == 0, (
        "購入候補だけの銘柄にマスタ行が作られています"
    )


@pytest.fixture()
def fake_fetch(monkeypatch):
    freeze_fetch_time(monkeypatch)

    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    main._fetch_lock = asyncio.Lock()
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client()
    )



def _seed_jquants_dividend(db, code, dividend=50):
    """J-Quants蓄積に年間配当予想を1件入れる（#502）。"""
    from app.jquants_fins import parse_fins_payload, store_rows
    store_rows(db, parse_fins_payload({"data": [{
        "DiscNo": f"TEST-{code}", "Code": f"{code}0",
        "DiscDate": "2026-09-24", "DiscTime": "15:00",
        "DocType": "FYFinancialStatements_Consolidated_JP",
        "CurPerType": "FY", "CurFYSt": "2026-04-01",
        "CurFYEn": "2027-03-31", "NxtFYSt": "2027-04-01",
        "NxtFYEn": "2028-03-31", "FSales": "1000000000",
        "FOP": "100000000", "FNP": "70000000", "FEPS": "100",
        "FDivAnn": str(dividend),
    }]}))
    db.commit()

def test_fetch_for_candidate_creates_no_master_row(db, fake_fetch):
    _seed_stock(db, "7777", "候補銘柄")
    db.execute("INSERT INTO candidates(code) VALUES ('7777')")
    db.commit()
    asyncio.run(main.fetch_all("batch"))
    assert _master_count(db, "7777") == 0, (
        "取得経路で購入候補のマスタ行が作られています"
    )


def test_fetch_for_holding_creates_master_row(db, fake_fetch):
    # 保有銘柄は取得時に配当が取れればマスタ行ができる（メンバー
    # 規則の取得経路側のピン）。
    _seed_stock(db, "9999", "テスト銘柄")
    _seed_holding_row(db, "9999")
    _seed_jquants_dividend(db, "9999")
    asyncio.run(main.fetch_all("batch"))
    assert _master_count(db, "9999") == 1
    row = db.execute(
        "SELECT * FROM dividend_benefits WHERE code = '9999'"
    ).fetchone()
    assert float(row["dividend_forecast"]) == 50.0  # J-Quants配当予想


def test_fetch_candidate_dividend_change_recorded_from_snapshot(
    db, fake_fetch
):
    # 候補の配当変化は候補側（前回の daily_snapshots の配当）を
    # 参照して検出・記録される。マスタ行は作られない。
    _seed_stock(db, "7777", "候補銘柄")
    db.execute("INSERT INTO candidates(code) VALUES ('7777')")
    prev_date = FROZEN_FETCH_TIME.date() - timedelta(days=1)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, dividend_forecast)"
        " VALUES ('7777', %s, 990, 980, 40)",
        (prev_date,),
    )
    db.commit()
    _seed_jquants_dividend(db, "7777")
    asyncio.run(main.fetch_all("batch"))
    changes = db.execute(
        "SELECT * FROM dividend_changes WHERE code = '7777'"
    ).fetchall()
    assert len(changes) == 1, "候補の配当変化が記録されていません"
    assert float(changes[0]["old_div"]) == 40.0
    assert float(changes[0]["new_div"]) == 50.0  # J-Quants配当予想
    snap = db.execute(
        "SELECT * FROM daily_snapshots WHERE code = '7777'"
        " ORDER BY snap_date DESC LIMIT 1"
    ).fetchone()
    assert float(snap["dividend_forecast"]) == 50.0
    assert _master_count(db, "7777") == 0


# ============================================================ 4. フィルタ

_FILTER_SEED = [
    # code, held, dividend, benefit_status
    ("3001", True, 40, "あり"),
    ("3002", True, 0, "なし"),
    ("3003", False, 40, "あり"),
    ("3004", True, 40, "なし"),
]


def _seed_filter_matrix(db):
    _require_new_tables(db, "benefits")
    for code, held, dividend, status in _FILTER_SEED:
        _seed_stock(db, code, f"銘柄{code}")
        if held:
            _seed_holding_row(db, code)
        _seed_master_row(db, code, dividend=dividend)
        _seed_benefit(
            db, code, status=status,
            value=5000 if status == "あり" else 0,
            desc="詰め合わせ" if status == "あり" else None,
        )


def _master_page_codes(page):
    codes = re.findall(r"finance\.yahoo\.co\.jp/quote/(\d+)", page)
    return set(codes)


def test_master_page_has_top_filters(client, db):
    _seed_filter_matrix(db)
    page = client.get("/master").text
    for label in ("配当あり", "優待あり", "保有中のみ"):
        assert label in page, f"フィルタ「{label}」がありません"
    # #252: 絞り込みはクライアント側で行うため、サーバ側の
    # クエリパラメタ用の name は操作部に置かない。
    for param in ("dividend_only", "benefit_only", "held_only"):
        assert f'name="{param}"' not in page, (
            f"サーバ側フィルタの操作部 {param} が残っています")


# #252: サーバ側のクエリパラメタ絞り込みは廃止され、/master は
# 常に全行を返す（条件の定義は従来どおりで、絞り込み自体は
# クライアント側の即時絞り込みで行う。そちらは
# tests_e2e/test_master_filter_252.py と
# tests/test_benefit_display_252.py で担保する）。
_ALL_FILTER_CODES = {"3001", "3002", "3003", "3004"}


def test_master_filter_dividend_only(client, db):
    _seed_filter_matrix(db)
    page = client.get("/master?dividend_only=1").text
    assert _master_page_codes(page) == _ALL_FILTER_CODES


def test_master_filter_benefit_only(client, db):
    _seed_filter_matrix(db)
    page = client.get("/master?benefit_only=1").text
    assert _master_page_codes(page) == _ALL_FILTER_CODES


def test_master_filter_held_only(client, db):
    _seed_filter_matrix(db)
    page = client.get("/master?held_only=1").text
    assert _master_page_codes(page) == _ALL_FILTER_CODES


def test_master_filter_combined_and_unfiltered(client, db):
    _seed_filter_matrix(db)
    page = client.get("/master?dividend_only=1&held_only=1").text
    assert _master_page_codes(page) == _ALL_FILTER_CODES
    page = client.get("/master").text
    assert _master_page_codes(page) == _ALL_FILTER_CODES


# ============================================ 5. 優待メモ・期限アラート


def _seed_memo_matrix(db):
    _require_new_tables(db, "benefits")
    # code, benefit_status, held
    matrix = [
        ("2001", "あり", True),
        ("2002", "廃止", True),
        ("2003", "なし", True),
        ("2004", "未設定", True),
        ("2005", "あり", False),
    ]
    for code, status, held in matrix:
        _seed_stock(db, code, f"銘柄{code}")
        if held:
            _seed_holding_row(db, code)
        _seed_master_row(db, code)
        _seed_benefit(db, code, status=status)


def test_benefit_memos_targets_are_ari_and_haishi_held(client, db):
    _seed_memo_matrix(db)
    # 2001 にメモ項目を持たせる（benefits 側の値が返ること）。
    db.execute(
        "UPDATE benefits SET shareholder_no = '000123456',"
        " handling_status = 'カタログ選び' WHERE code = '2001'"
    )
    db.commit()
    rows = client.get("/api/v1/benefit-memos").json()
    assert {r["code"] for r in rows} == {"2001", "2002"}, rows
    by_code = {r["code"]: r for r in rows}
    # 銘柄名は stocks から引く。
    assert by_code["2001"]["name"] == "銘柄2001"
    assert by_code["2002"]["name"] == "銘柄2002"
    assert by_code["2001"]["shareholder_no"] == "000123456"
    assert _memo_status(by_code["2001"]) == "カタログ選び"


def test_benefit_memo_put_updates_benefits_row(client, db):
    _seed_memo_matrix(db)
    r = client.put(
        "/api/v1/benefit-memos/2001",
        json={"shareholder_no": "000777", "status": "申込済み",
              "deadline_1": "2027-04-30", "delivery_waiting": True},
    )
    if r.status_code == 422:
        # 対応状態の項目名が handling_status へ改名された場合は
        # そちらで送り直す（API 項目名はどちらでもよい契約）。
        r = client.put(
            "/api/v1/benefit-memos/2001",
            json={"shareholder_no": "000777",
                  "handling_status": "申込済み",
                  "deadline_1": "2027-04-30", "delivery_waiting": True},
        )
    assert r.status_code == 200, r.text
    row = db.execute(
        "SELECT * FROM benefits WHERE code = '2001'"
    ).fetchone()
    assert row["shareholder_no"] == "000777"
    assert row["handling_status"] == "申込済み"
    assert row["deadline_1"].isoformat() == "2027-04-30"
    assert row["delivery_waiting"] is True
    assert "benefit_memos" not in _tables(db)


def _today():
    return datetime.now(JST).date()


def _in(days):
    return (_today() + timedelta(days=days)).isoformat()


def _seed_alert_target(db, code, status):
    _require_new_tables(db, "benefits")
    _seed_stock(db, code, f"銘柄{code}")
    _seed_holding_row(db, code)
    _seed_master_row(db, code)
    _seed_benefit(db, code, status=status)


def test_deadline_alert_for_haishi_status(client, db):
    _seed_alert_target(db, "2002", "廃止")
    r = client.put(
        "/api/v1/benefit-memos/2002", json={"deadline_1": _in(5)}
    )
    assert r.status_code == 200, r.text
    page = client.get("/summary").text
    assert "優待期限アラート" in page
    assert "2002" in page


def test_deadline_alert_for_ari_status(client, db):
    _seed_alert_target(db, "2001", "あり")
    r = client.put(
        "/api/v1/benefit-memos/2001", json={"deadline_1": _in(5)}
    )
    assert r.status_code == 200, r.text
    assert "優待期限アラート" in client.get("/summary").text
    assert "優待期限アラート" in client.get("/benefit-memos").text


def test_deadline_no_alert_for_nashi_status(client, db):
    _seed_alert_target(db, "2003", "なし")
    r = client.put(
        "/api/v1/benefit-memos/2003", json={"deadline_1": _in(5)}
    )
    assert r.status_code == 200, r.text
    # /summary では節は常時表示され、空状態でアラートがないことを示す。
    page = client.get("/summary").text
    assert "優待期限アラート" in page
    assert "期限が近い優待はまだありません。" in page
    # /benefit-memos 側は従来どおり、アラートが無ければ見出しなし。
    assert "優待期限アラート" not in client.get("/benefit-memos").text
