"""購入候補画面の是正: 優先度ランク・フィルタ新設・登録フォームの
銘柄コード入力の型（docs/screens/candidates.md／summary.md）。

確定仕様（タスク指示＋画面仕様）:

1. 優先度ランク（新機能）:
   - candidates に優先度を持たせる。値は A／B／C の3段階＋未設定
     （NULL）可。DB追加は Alembic マイグレーション
     （web/migrations/versions/、既存 0004 の次のリビジョン。
     既存の流儀に倣い冪等な形）。
   - PUT /api/v1/candidates/{code} で priority を受け付け、
     A／B／C／null（未設定に戻す）を保存できる。それ以外は 422。
   - 優先度が実際に変化したときも判断更新日
     （judgment_updated_on）が当日（JST）に更新される。変化が
     無ければ更新されない。
   - 一覧（GET /candidates の HTML と /candidates/rows
     フラグメント、および GET /api/v1/candidates）に優先度が出る。
     一覧表の列は方針の隣。未設定は空（または既存の未設定表示の
     流儀に沿う）。
   - サマリーの「希望購入価格に到達した購入候補」
     （candidates_at_target 経由）は優先度の高い順
     （A→B→C→未設定の順）に並び、各行にランク（A／B／C、
     未設定はその旨）が含まれる。
2. フィルタ新設: /candidates/rows が reached=1／benefit=1／
   policy=<値>（完全一致）／priority=A|B|C と、指標の下限・上限
   （yield_min/yield_max/per_min/per_max/pbr_min/pbr_max/
   equity_min/equity_max）を受け取り、サーバ側で絞り込む。
   既存のソート sort/dir と併用可。希望購入価格への到達は
   現在値が希望購入価格以下（価格が無い行は到達とみなさない）。
   指標の値が無い行は、その指標に条件を指定した場合は対象外。
   条件に合う行が0件のときはフラグメントは0行を返す。
3. 登録フォームの銘柄コード入力は名前解決に
   GET /api/v1/stocks/resolve/{code} を使う（現行の
   /api/v1/candidates/preview/{code} によるプレビューは名前解決の
   用途では置き換える）。引けないコードのときは登録ボタン
   （確定ボタン）を押せない。解決できたときは銘柄名を表示し、
   ボタンを押せる（この振る舞いの実ブラウザ確認は
   tests_e2e/test_candidates_priority_filter.py）。

仕様に無い点は発明せず、次の点は実装の選択を許す形にしてある
（テスト作成担当から実装担当への申し送り）:

- 優先度の DB カラム名は、API フィールド名 priority に対応する
  ものとしてテストコードには固定しない。candidates の既知カラム
  （code／added_at／policy／memo／target_price／
  judgment_updated_on）以外の追加カラムがちょうど1つであることを
  確認し、その名前を information_schema から発見して使う
  （#240 の判断更新日テストと同じ流儀）。型は固定しない
  （A／B／C／NULL が保持できればよい）。
- 「当日」の時計の出所は固定しない。変化の有無は過去のセンチネル日
  （2020-01-01）との比較で決定的に判定し、変化後の値は「固定した
  日付・JST の当日・DB の CURRENT_DATE」のいずれかであることまでを
  確認する（#240 と同じ流儀）。
- 未設定の表示は、空セルでも「―」でもよいとする（タスク指示:
  「未設定は空（または既存の未設定表示の流儀に沿う）」）。
  サマリー側の未設定は画面仕様 summary.md の「未設定の場合は
  その旨」に従い「未設定」の文言が出ることまでを確認する。
"""
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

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

from app.config import JST
from app.core import candidates as candidates_core
from app.services import candidates_at_target, update_candidate

REPO_ROOT = Path(__file__).resolve().parent.parent
VERSIONS_DIR = REPO_ROOT / "web" / "migrations" / "versions"

KNOWN_CANDIDATE_COLUMNS = {
    "code", "added_at", "policy", "memo", "target_price",
    "judgment_updated_on",
}
SENTINEL_DATE = date(2020, 1, 1)
FROZEN_MOMENT = datetime(2026, 12, 10, 12, 0, tzinfo=JST)


# ---------------------------------------------------------------- helpers


def _column_names(conn):
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'candidates'"
    ).fetchall()
    return {
        r["column_name"] if isinstance(r, dict) else r[0] for r in rows
    }


def _priority_column(conn):
    """優先度のカラム名を information_schema から発見する。"""
    extra = _column_names(conn) - KNOWN_CANDIDATE_COLUMNS
    assert len(extra) == 1, (
        "candidates に優先度の追加カラムがちょうど1つ必要です"
        f"（既知カラム以外: {sorted(extra)}）"
    )
    return extra.pop()


def _get_priority(conn, code):
    column = _priority_column(conn)
    row = conn.execute(
        f'SELECT "{column}" AS priority FROM candidates WHERE code = %s',
        (code,),
    ).fetchone()
    return row["priority"] if isinstance(row, dict) else row[0]


def _set_priority(conn, code, value):
    column = _priority_column(conn)
    conn.execute(
        f'UPDATE candidates SET "{column}" = %s WHERE code = %s',
        (value, code),
    )
    conn.commit()


def _get_judgment(conn, code):
    row = conn.execute(
        "SELECT judgment_updated_on AS judgment FROM candidates"
        " WHERE code = %s",
        (code,),
    ).fetchone()
    return row["judgment"] if isinstance(row, dict) else row[0]


def _set_judgment(conn, code, value):
    conn.execute(
        "UPDATE candidates SET judgment_updated_on = %s"
        " WHERE code = %s",
        (value, code),
    )
    conn.commit()


def _freeze_candidate_clocks(monkeypatch):
    """candidates まわりのモジュールの datetime を固定する
    （conftest.freeze_fetch_time と #240 テストの流儀）。"""
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return FROZEN_MOMENT.replace(tzinfo=None)
            return FROZEN_MOMENT.astimezone(tz)

    from app import main, services
    from app.routes import master as master_routes

    for module in (candidates_core, services, main, master_routes):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", FrozenDateTime)


def _acceptable_today(conn):
    row = conn.execute("SELECT CURRENT_DATE AS today").fetchone()
    db_today = row["today"] if isinstance(row, dict) else row[0]
    return {FROZEN_MOMENT.date(), datetime.now(JST).date(), db_today}


def _seed_one(db, code="7777", policy="配当・優待", memo="決算を見る",
              target_price=1200):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, '候補銘柄', '東証')",
        (code,),
    )
    db.execute(
        "INSERT INTO candidates(code, policy, memo, target_price)"
        " VALUES (%s, %s, %s, %s)",
        (code, policy, memo, target_price),
    )
    db.commit()


# code, name, policy, benefit, close, prev, div, yield, per, pbr,
# equity, target, priority, seq
_ROWS = [
    ("5001", "アルファ", "配当", "あり", 900, 950, 36, 4.0, 10, 1.0,
     50, 1000, "A", 1),
    ("5002", "ベータ", "値上がり", "なし", 2000, 1900, 40, 2.0, 20, 2.0,
     30, 1500, "B", 2),
    ("5003", "ガンマ", "配当・優待", "あり", 1500, 1500, 45, 3.0, 15, 1.5,
     40, 1500, "C", 3),
    ("5004", "デルタ", "優待", None, 800, 820, 8, 1.0, 5, 0.8,
     60, 1000, None, 4),
    ("5005", "イプシロン", "配当", "なし", None, None, None, None, None,
     None, None, 1000, "A", 5),
]

INITIAL_ORDER = ["5001", "5002", "5003", "5004", "5005"]


def _seed(db, with_priorities=False):
    for (code, name, policy, benefit, close, prev, div, yld, per, pbr,
         eq, target, priority, seq) in _ROWS:
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO candidates(code, added_at, policy, target_price)"
            " VALUES (%s, '2026-01-01 10:00:00+09'::timestamptz"
            " + (%s || ' days')::interval, %s, %s)",
            (code, seq, policy, target),
        )
        if benefit is not None:
            db.execute(
                "INSERT INTO benefits(code, benefit_status)"
                " VALUES (%s, %s)",
                (code, benefit),
            )
        if close is not None:
            db.execute(
                "INSERT INTO daily_snapshots(code, snap_date, close_price,"
                " prev_close, dividend_forecast, dividend_yield, per,"
                " pbr, equity_ratio) VALUES (%s, '2026-04-01', %s, %s,"
                " %s, %s, %s, %s, %s)",
                (code, close, prev, div, yld, per, pbr, eq),
            )
    db.commit()
    if with_priorities:
        for row in _ROWS:
            if row[12] is not None:
                _set_priority(db, row[0], row[12])


def _codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


def _rows(client, **params):
    r = client.get("/candidates/rows", params=params)
    assert r.status_code == 200, r.text
    return _codes(r.text)


def _header_cells(html):
    thead = re.search(r"<thead>(.*?)</thead>", html, re.S)
    assert thead, "候補表の thead が見つかりません"
    return re.findall(r"<th[^>]*>([^<]*)</th>", thead.group(1))


def _row_cells(html, code):
    for tr in re.findall(r"<tr>(.*?)</tr>", html, re.S):
        if f"quote/{code}" not in tr:
            continue
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        return [re.sub(r"<[^>]+>", "", c).strip() for c in cells]
    raise AssertionError(f"行が見つかりません: {code}")


# ------------------------------------------- リビジョンの形（ファイル）


def test_new_revision_0005_chained_from_0004():
    files = sorted(p.name for p in VERSIONS_DIR.glob("*.py"))
    assert "0004_master_reorg_114.py" in files
    new_files = [f for f in files if f.startswith("0005")]
    assert len(new_files) == 1, (
        f"0005 リビジョンは1つだけのはずです: {files}"
    )
    text = (VERSIONS_DIR / new_files[0]).read_text(encoding="utf-8")
    assert re.search(
        r"down_revision\s*=\s*['\"]0004_master_reorg_114['\"]", text
    ), "新規リビジョンの down_revision は 0004 でなければなりません"
    assert not re.search(
        r"(?m)^revision\s*=\s*['\"]0004_master_reorg_114['\"]", text
    ), "新規リビジョンの revision が 0004 と重複しています"


def test_new_revision_uses_idempotent_guards():
    new_files = [p for p in VERSIONS_DIR.glob("0005*.py")]
    assert len(new_files) == 1
    text = new_files[0].read_text(encoding="utf-8")
    # 既存リビジョンの流儀（ADD COLUMN IF NOT EXISTS、または
    # information_schema を見て条件分岐する DO ブロック）で、
    # 再適用しても壊れない形になっていること。
    assert "IF NOT EXISTS" in text or "information_schema" in text, (
        "新規リビジョンが冪等な形になっていません"
    )


# ------------------------------------------- マイグレーションの振る舞い


def _run_alembic(db_url, *args):
    env = dict(os.environ, DATABASE_URL=db_url)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), *args],
        cwd=WEB_DIR, env=env, capture_output=True, text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} が失敗しました:\n"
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
    scratch = f"{base}_prio_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(scratch_db_url(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def test_upgrade_from_0004_adds_priority_column(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    _run_alembic(url, "upgrade", "0004_master_reorg_114")
    # 0004 時点では優先度カラムはまだ無い。
    assert _column_names(scratch_db) == KNOWN_CANDIDATE_COLUMNS
    scratch_db.execute(
        "INSERT INTO candidates(code, policy, memo, target_price)"
        " VALUES ('1111', '配当', '既存メモ', 1000)"
    )
    scratch_db.commit()

    _run_alembic(url, "upgrade", "head")

    column = _priority_column(scratch_db)
    assert column in _column_names(scratch_db)
    # 既存行は残り、優先度は未設定（NULL）で始まる。
    assert _get_priority(scratch_db, "1111") is None
    row = scratch_db.execute(
        "SELECT memo FROM candidates WHERE code = '1111'"
    ).fetchone()
    assert (row["memo"] if isinstance(row, dict) else row[0]) == "既存メモ"


def test_upgrade_is_repeatable_after_stamp_back(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    _run_alembic(url, "upgrade", "head")
    _priority_column(scratch_db)
    # alembic_version を 0004 に戻して head を当て直しても壊れない
    # （既存リビジョンの冪等な流儀）。
    _run_alembic(url, "stamp", "0004_master_reorg_114")
    _run_alembic(url, "upgrade", "head")
    _priority_column(scratch_db)


# ------------------------------------------------------- 優先度の保存


def test_put_priority_accepts_each_rank(client, db):
    _seed_one(db)
    for rank in ("A", "B", "C"):
        r = client.put("/api/v1/candidates/7777", json={"priority": rank})
        assert r.status_code == 200, r.text
        assert r.json()["priority"] == rank
        assert _get_priority(db, "7777") == rank


def test_put_priority_null_clears_to_unset(client, db):
    _seed_one(db)
    r = client.put("/api/v1/candidates/7777", json={"priority": "A"})
    assert r.status_code == 200 and r.json()["priority"] == "A"
    r = client.put("/api/v1/candidates/7777", json={"priority": None})
    assert r.status_code == 200, r.text
    assert r.json()["priority"] is None
    assert _get_priority(db, "7777") is None


def test_put_priority_invalid_values_are_422(client, db):
    _seed_one(db)
    for bad in ("D", "a", "", "AA", "Ａ"):
        r = client.put("/api/v1/candidates/7777", json={"priority": bad})
        assert r.status_code == 422, (bad, r.status_code, r.text)
    # 不正値では既存の値も壊れない。
    assert _get_priority(db, "7777") is None


def test_put_priority_partial_update_keeps_other_fields(client, db):
    _seed_one(db)
    r = client.put("/api/v1/candidates/7777", json={"priority": "B"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["priority"] == "B"
    assert body["policy"] == "配当・優待"
    assert body["memo"] == "決算を見る"
    assert body["target_price"] == 1200.0


def test_update_candidate_service_stores_priority(db):
    _seed_one(db)
    _priority_column(db)  # カラムが無ければここで仕様どおりに失敗する
    assert update_candidate(db, "7777", priority="C") is True
    db.commit()
    assert _get_priority(db, "7777") == "C"


# ------------------------------------------- 優先度と判断更新日の連動


def test_priority_change_updates_judgment_date(client, db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_one(db)
    _set_judgment(db, "7777", SENTINEL_DATE)
    r = client.put("/api/v1/candidates/7777", json={"priority": "A"})
    assert r.status_code == 200, r.text
    value = _get_judgment(db, "7777")
    assert value != SENTINEL_DATE
    assert value in _acceptable_today(db)


def test_priority_same_value_keeps_judgment_date(client, db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_one(db)
    _set_priority(db, "7777", "A")
    _set_judgment(db, "7777", SENTINEL_DATE)
    r = client.put("/api/v1/candidates/7777", json={"priority": "A"})
    assert r.status_code == 200, r.text
    assert _get_judgment(db, "7777") == SENTINEL_DATE


def test_priority_clear_counts_as_change(client, db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_one(db)
    _set_priority(db, "7777", "A")
    _set_judgment(db, "7777", SENTINEL_DATE)
    r = client.put("/api/v1/candidates/7777", json={"priority": None})
    assert r.status_code == 200, r.text
    value = _get_judgment(db, "7777")
    assert value != SENTINEL_DATE
    assert value in _acceptable_today(db)


def test_priority_omitted_keeps_value_and_judgment(client, db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_one(db)
    _set_priority(db, "7777", "B")
    _set_judgment(db, "7777", SENTINEL_DATE)
    # priority を含まない更新では、優先度も判断更新日も動かない
    # （メモも同値なので判断更新日は変わらない）。
    r = client.put("/api/v1/candidates/7777", json={"memo": "決算を見る"})
    assert r.status_code == 200, r.text
    assert r.json()["priority"] == "B"
    assert _get_priority(db, "7777") == "B"
    assert _get_judgment(db, "7777") == SENTINEL_DATE


# ------------------------------------------------------- 一覧への表示


def test_api_list_includes_priority(client, db):
    _seed(db, with_priorities=True)
    listed = client.get("/api/v1/candidates").json()
    by_code = {c["code"]: c.get("priority") for c in listed}
    assert by_code == {
        "5001": "A", "5002": "B", "5003": "C",
        "5004": None, "5005": "A",
    }


def test_page_has_priority_column_next_to_policy(client, db):
    _seed(db)
    headers = _header_cells(client.get("/candidates").text)
    assert "優先度" in headers, f"優先度列がありません: {headers}"
    assert headers.index("優先度") == headers.index("方針") + 1, (
        f"優先度列は方針の隣でなければなりません: {headers}"
    )


def test_page_rows_show_priority_values(client, db):
    _seed(db, with_priorities=True)
    page = client.get("/candidates").text
    for code, policy, rank in (
        ("5001", "配当", "A"), ("5002", "値上がり", "B"),
        ("5003", "配当・優待", "C"),
    ):
        cells = _row_cells(page, code)
        assert cells[cells.index(policy) + 1] == rank, (code, cells)
    # 未設定は空（または既存の未設定表示「―」）。
    cells = _row_cells(page, "5004")
    assert cells[cells.index("優待") + 1] in ("", "―"), cells


def test_rows_fragment_shows_priority_values(client, db):
    _seed(db, with_priorities=True)
    fragment = client.get("/candidates/rows").text
    cells = _row_cells(fragment, "5001")
    assert cells[cells.index("配当") + 1] == "A", cells


# ------------------------------------------------------------- フィルタ


def test_rows_filter_reached(client, db):
    _seed(db)
    # 5001: 900<=1000、5003: 1500<=1500、5004: 800<=1000 が到達。
    # 5002 は未到達、5005 は価格が無いので到達とみなさない。
    assert _rows(client, reached="1") == ["5001", "5003", "5004"]


def test_rows_filter_benefit(client, db):
    _seed(db)
    assert _rows(client, benefit="1") == ["5001", "5003"]


def test_rows_filter_policy_exact_match(client, db):
    _seed(db)
    # 完全一致: 「配当」は「配当・優待」(5003) を含まない。
    assert _rows(client, policy="配当") == ["5001", "5005"]
    assert _rows(client, policy="配当・優待") == ["5003"]
    assert _rows(client, policy="優待") == ["5004"]


def test_rows_filter_priority(client, db):
    _seed(db, with_priorities=True)
    assert _rows(client, priority="A") == ["5001", "5005"]
    assert _rows(client, priority="B") == ["5002"]
    assert _rows(client, priority="C") == ["5003"]


def test_rows_filter_yield_range(client, db):
    _seed(db)
    assert _rows(client, yield_min="3") == ["5001", "5003"]
    assert _rows(client, yield_max="2") == ["5002", "5004"]
    assert _rows(client, yield_min="2", yield_max="3") == ["5002", "5003"]


def test_rows_filter_per_range(client, db):
    _seed(db)
    assert _rows(client, per_min="12") == ["5002", "5003"]
    assert _rows(client, per_max="10") == ["5001", "5004"]


def test_rows_filter_pbr_range(client, db):
    _seed(db)
    assert _rows(client, pbr_min="1.5") == ["5002", "5003"]
    assert _rows(client, pbr_max="1.0") == ["5001", "5004"]


def test_rows_filter_equity_range(client, db):
    _seed(db)
    assert _rows(client, equity_min="45") == ["5001", "5004"]
    assert _rows(client, equity_max="40") == ["5002", "5003"]


def test_rows_filter_metric_excludes_rows_without_snapshot(client, db):
    _seed(db)
    # 5005 はスナップショットが無い（指標の値が無い）ため、上限だけの
    # 条件でも対象外になる（値を 0 とみなして含めてはならない）。
    assert _rows(client, yield_max="99") == [
        "5001", "5002", "5003", "5004"]
    assert _rows(client, per_max="99") == [
        "5001", "5002", "5003", "5004"]


def test_rows_filter_combined_conditions_are_and(client, db):
    _seed(db, with_priorities=True)
    assert _rows(client, reached="1", benefit="1") == ["5001", "5003"]
    assert _rows(client, reached="1", priority="A") == ["5001"]
    assert _rows(client, benefit="1", yield_min="3.5") == ["5001"]


def test_rows_filter_combines_with_sort(client, db):
    _seed(db)
    # 到達した候補を現在値の降順に: 1500, 900, 800。
    assert _rows(client, reached="1", sort="close_price", dir="desc") == [
        "5003", "5001", "5004"]


def test_rows_filter_no_match_returns_zero_rows(client, db):
    _seed(db)
    r = client.get("/candidates/rows", params={"yield_min": "99"})
    assert r.status_code == 200, r.text
    assert _codes(r.text) == []
    assert "<tr" not in r.text


def test_rows_no_filter_params_returns_all(client, db):
    _seed(db)
    assert _rows(client) == INITIAL_ORDER


# ------------------------------------------- サマリーの到達候補の並び


def _seed_target(db):
    # code, priority, close, target（全て到達側。6005 だけ未到達）
    rows = [
        ("6001", "C", 900, 1000),
        ("6002", "A", 900, 1000),
        ("6003", None, 900, 1000),
        ("6004", "B", 900, 1000),
        ("6005", "A", 2000, 1000),
    ]
    for code, priority, close, target in rows:
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')",
            (code, f"銘柄{code}"),
        )
        db.execute(
            "INSERT INTO candidates(code, target_price) VALUES (%s, %s)",
            (code, target),
        )
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " prev_close) VALUES (%s, '2026-04-01', %s, %s)",
            (code, close, close),
        )
    db.commit()
    for code, priority, _close, _target in rows:
        if priority is not None:
            _set_priority(db, code, priority)


def test_candidates_at_target_ordered_by_priority(db):
    _seed_target(db)
    rows = candidates_at_target(db)
    # A→B→C→未設定の順。未到達の 6005（A）は含まれない。
    assert [r["code"] for r in rows] == ["6002", "6004", "6001", "6003"]
    assert [r.get("priority") for r in rows] == ["A", "B", "C", None]


def test_summary_target_section_order_and_rank(client, db):
    _seed_target(db)
    page = client.get("/summary").text
    start = page.index("希望購入価格に到達した購入候補")
    section = page[start:]
    next_h2 = section.find("<h2", 10)
    if next_h2 != -1:
        section = section[:next_h2]
    assert "優先度" in section
    assert _codes(section) == ["6002", "6004", "6001", "6003"]
    # 未設定の行にはその旨が出る。
    cells = _row_cells(section, "6003")
    assert "未設定" in cells, cells
    cells = _row_cells(section, "6002")
    assert "A" in cells, cells


# ------------------------------------------- 登録フォームの名前解決


def test_candidate_form_uses_stock_resolve(client, db):
    page = client.get("/candidates").text
    assert "/api/v1/stocks/resolve/" in page, (
        "登録フォームが名前解決エンドポイントへ配線されていません"
    )


def test_candidate_form_no_longer_uses_preview_for_resolution(client, db):
    page = client.get("/candidates").text
    assert "/api/v1/candidates/preview/" not in page, (
        "名前解決の用途で候補プレビューが残っています"
    )


def test_candidate_submit_disabled_until_resolved(client, db):
    page = client.get("/candidates").text
    form = page[page.index('id="candidate-form"'):]
    form = form[:form.index("</form>")]
    m = re.search(
        r"<button[^>]*id=\"candidate-submit\"[^>]*>(.*?)</button>",
        form, re.S,
    )
    assert m is not None
    assert "disabled" in m.group(0), (
        "名前解決できるまで登録ボタンは押せないはずです"
    )
