"""Issue #240: 購入候補の「取得日」列を外し、「判断更新日」列を追加する。

確定仕様（Issue #240 本文＋コメント3件の最終形）:

1. 一覧表（candidates.html）から「取得日」列（snap_date の表示）を
   外す。snap_date のデータ自体は保持する。
2. candidates テーブルに判断更新日を保持する列を、Alembic の新規
   リビジョン（down_revision = 0001_baseline）として追加する。
   schema.sql への ALTER 追記はしない（schema.sql は #239 で削除済み）。
3. 同じリビジョンの中で、実装時点でメモが空でない候補の判断更新日を
   2026-12-04 で埋める。メモが空の行は埋めない。
4. update_candidate（許可フィールドは policy／memo／target_price）で、
   渡されたフィールドのうち少なくとも1つの値が現在の保存値と実際に
   異なる場合にだけ、判断更新日をその時点の日付に更新する。値が
   変わらない保存・変更なしの保存では動かさない。登録直後は空。
5. 一覧表に「判断更新日」列を追加する。位置はメモ列の後ろ。日付表示
   （.date クラス、値が無ければ「―」）、共通ソートの対象に含める。
6. DESIGN.md 第12節に用語「判断更新日」を登録する（方針・メモ・
   希望購入価格のいずれかの変化＝投資判断の更新を表す日付）。
   既存エントリ「購入候補の価格の日付は『取得日』」は、購入候補表に
   おける対象が無くなるため、その文言のまま残っていないこと。

仕様に無い点は発明せず、次の2点は実装の選択を許す形にしてある
（テスト作成担当から実装担当への申し送り）:

- 判断更新日の DB カラム名は仕様で指定されていない。そのため
  カラム名を固定せず、candidates の既知カラム（code／added_at／
  policy／memo／target_price、および後続リビジョンで追加された
  優先度 priority）以外の追加カラムがちょうど1つであることを
  確認し、その名前を information_schema から発見して使う。
  型は「日付」であること（date 型）までを仕様として固定する。
- 「その時点の日付」の時計の出所（Python 側の JST 日付か、DB の
  CURRENT_DATE か）は仕様で指定されていない。そのため変化の有無は
  過去のセンチネル日（2020-01-01）との比較で決定的に判定し、
  変化後の値は「固定した日付・JST の当日・DB の CURRENT_DATE」の
  いずれかであることまでを確認する。実時刻そのものへの依存は
  しない（freeze の流儀は conftest.freeze_fetch_time に倣い、
  candidates まわりのモジュールの datetime を固定する）。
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
from app.services import list_candidate_rows, update_candidate

REPO_ROOT = Path(__file__).resolve().parent.parent
VERSIONS_DIR = REPO_ROOT / "web" / "migrations" / "versions"
TEMPLATE = (
    REPO_ROOT / "web" / "app" / "templates" / "candidates.html"
)
# #262 単位F: 購入候補の行は candidates_rows.html に分離した。
ROWS_TEMPLATE = (
    REPO_ROOT / "web" / "app" / "templates" / "candidates_rows.html"
)
DESIGN_MD = REPO_ROOT / "DESIGN.md"

KNOWN_CANDIDATE_COLUMNS = {"code", "added_at", "policy", "memo",
                           "target_price"}
# 判断更新日の発見では、後続リビジョンで追加された既知カラムも
# 除外する。優先度（priority、Alembic 0005 で追加。発見方式は
# tests/test_candidates_priority_filter.py の既知カラム集合と
# 矛盾しない）もその1つで、判断更新日ではない。
KNOWN_COLUMNS_FOR_JUDGMENT_DISCOVERY = KNOWN_CANDIDATE_COLUMNS | {
    "priority",
}
BACKFILL_DATE = date(2026, 12, 4)
SENTINEL_DATE = date(2020, 1, 1)
FROZEN_MOMENT = datetime(2026, 12, 10, 12, 0, tzinfo=JST)


# ---------------------------------------------------------------- helpers


def _judgment_column(conn):
    """判断更新日のカラム名を information_schema から発見する。"""
    rows = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'candidates'"
    ).fetchall()
    if isinstance(rows[0], dict):
        pairs = [(r["column_name"], r["data_type"]) for r in rows]
    else:
        pairs = [(r[0], r[1]) for r in rows]
    extra = [(name, dtype) for name, dtype in pairs
             if name not in KNOWN_COLUMNS_FOR_JUDGMENT_DISCOVERY]
    assert len(extra) == 1, (
        "candidates に判断更新日の追加カラムがちょうど1つ必要です"
        f"（既知カラム以外: {extra}）"
    )
    name, dtype = extra[0]
    assert dtype == "date", (
        f"判断更新日のカラム {name} は date 型であるべきです: {dtype}"
    )
    return name


def _get_judgment(conn, code):
    column = _judgment_column(conn)
    row = conn.execute(
        f'SELECT "{column}" AS judgment FROM candidates WHERE code = %s',
        (code,),
    ).fetchone()
    return row["judgment"]


def _set_judgment(conn, code, value):
    column = _judgment_column(conn)
    conn.execute(
        f'UPDATE candidates SET "{column}" = %s WHERE code = %s',
        (value, code),
    )
    conn.commit()


def _seed_candidate(conn, code="7777", policy="配当・優待",
                    memo="決算を見る", target_price=1200):
    conn.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, '候補銘柄', '東証')",
        (code,),
    )
    conn.execute(
        "INSERT INTO candidates(code, policy, memo, target_price)"
        " VALUES (%s, %s, %s, %s)",
        (code, policy, memo, target_price),
    )
    conn.commit()


def _freeze_candidate_clocks(monkeypatch):
    """candidates まわりのモジュールの datetime を固定する。

    conftest.freeze_fetch_time の流儀（FrozenDateTime で now() を
    固定）に倣う。属性を持たないモジュールは対象外にする。
    """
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
    """「その時点の日付」として許容する値の集合。

    時計の出所が仕様で決まっていないため、固定した日付・JST の
    当日・DB の CURRENT_DATE のいずれかであればよいとする。
    """
    row = conn.execute("SELECT CURRENT_DATE AS today").fetchone()
    db_today = row["today"]
    return {FROZEN_MOMENT.date(), datetime.now(JST).date(), db_today}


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
    scratch = f"{base}_judge240_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(scratch_db_url(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _scratch_columns(conn):
    return {
        row[0]
        for row in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'candidates'"
        ).fetchall()
    }


# ------------------------------------------- リビジョンの形（ファイル）


def test_exactly_one_new_revision_chained_from_baseline():
    # Issue #88 で 0003 が追加され「baseline の次は1つだけ」の前提は
    # 終わったため、ここでは本 Issue の 0002 が baseline から
    # 繋がることだけを確認する（後続リビジョンの存在は妨げない）。
    files = sorted(p.name for p in VERSIONS_DIR.glob("*.py"))
    assert "0001_baseline.py" in files
    new_files = [f for f in files if f.startswith("0002")]
    assert len(new_files) == 1, (
        f"0002 リビジョンは1つだけのはずです: {files}"
    )
    text = (VERSIONS_DIR / new_files[0]).read_text(encoding="utf-8")
    assert re.search(
        r"down_revision\s*=\s*['\"]0001_baseline['\"]", text
    ), "新規リビジョンの down_revision は 0001_baseline でなければなりません"
    assert not re.search(
        r"(?m)^revision\s*=\s*['\"]0001_baseline['\"]", text
    ), "新規リビジョンの revision が baseline と重複しています"


# ------------------------------------------- マイグレーションの振る舞い


def test_upgrade_from_baseline_adds_judgment_column(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    _run_alembic(url, "0001_baseline")
    assert _scratch_columns(scratch_db) == KNOWN_CANDIDATE_COLUMNS

    _run_alembic(url, "head")
    column = _judgment_column(scratch_db)
    assert column in _scratch_columns(scratch_db)


def test_upgrade_backfills_only_candidates_with_memo(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    _run_alembic(url, "0001_baseline")
    # 実装時点の既存データを baseline の形で用意する。
    scratch_db.execute(
        "INSERT INTO candidates(code, policy, memo, target_price) VALUES"
        " ('1111', '配当', '書き直し中のメモ', 1000),"
        " ('2222', '配当', NULL, 2000),"
        " ('3333', NULL, '', NULL),"
        " ('4444', NULL, NULL, NULL)"
    )
    scratch_db.commit()

    _run_alembic(url, "head")

    column = _judgment_column(scratch_db)
    values = {
        row[0]: row[1]
        for row in scratch_db.execute(
            f'SELECT code, "{column}" FROM candidates'
        ).fetchall()
    }
    # メモが空でない行だけが 2026-12-04 で埋まる。
    assert values["1111"] == BACKFILL_DATE
    # メモが NULL・空文字の行（方針や希望購入価格だけの行を含む）は
    # 埋めない。
    assert values["2222"] is None
    assert values["3333"] is None
    assert values["4444"] is None


# ------------------------------------------------------- 更新ロジック


def test_registered_candidate_judgment_starts_empty(db):
    _seed_candidate(db, policy=None, memo=None, target_price=None)
    assert _get_judgment(db, "7777") is None


def test_update_memo_change_sets_judgment_date(db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_candidate(db)
    _set_judgment(db, "7777", SENTINEL_DATE)
    assert update_candidate(db, "7777", memo="新しいメモ") is True
    db.commit()
    value = _get_judgment(db, "7777")
    assert value != SENTINEL_DATE
    assert value in _acceptable_today(db)


def test_update_policy_change_sets_judgment_date(db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_candidate(db)
    _set_judgment(db, "7777", SENTINEL_DATE)
    assert update_candidate(db, "7777", policy="値上がり") is True
    db.commit()
    value = _get_judgment(db, "7777")
    assert value != SENTINEL_DATE
    assert value in _acceptable_today(db)


def test_update_target_price_change_sets_judgment_date(db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_candidate(db)
    _set_judgment(db, "7777", SENTINEL_DATE)
    assert update_candidate(db, "7777", target_price=1500) is True
    db.commit()
    value = _get_judgment(db, "7777")
    assert value != SENTINEL_DATE
    assert value in _acceptable_today(db)


def test_update_clearing_a_field_counts_as_change(db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_candidate(db)
    _set_judgment(db, "7777", SENTINEL_DATE)
    assert update_candidate(db, "7777", memo=None) is True
    db.commit()
    value = _get_judgment(db, "7777")
    assert value != SENTINEL_DATE
    assert value in _acceptable_today(db)


def test_update_without_change_keeps_judgment_date(db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_candidate(db)
    _set_judgment(db, "7777", SENTINEL_DATE)
    # 保存値とまったく同じ値での保存では動かさない。希望購入価格は
    # 型が違っても（float 1200.0 vs 保存値 1200）同じ値なら無変更。
    assert update_candidate(
        db, "7777", policy="配当・優待", memo="決算を見る",
        target_price=1200.0,
    ) is True
    db.commit()
    assert _get_judgment(db, "7777") == SENTINEL_DATE


def test_update_same_single_field_keeps_judgment_date(db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_candidate(db)
    _set_judgment(db, "7777", SENTINEL_DATE)
    assert update_candidate(db, "7777", memo="決算を見る") is True
    db.commit()
    assert _get_judgment(db, "7777") == SENTINEL_DATE


def test_update_with_no_fields_keeps_judgment_date(db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_candidate(db)
    _set_judgment(db, "7777", SENTINEL_DATE)
    assert update_candidate(db, "7777") is True
    db.commit()
    assert _get_judgment(db, "7777") == SENTINEL_DATE


def test_first_change_from_empty_sets_judgment_date(db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed_candidate(db, policy=None, memo=None, target_price=None)
    assert _get_judgment(db, "7777") is None
    assert update_candidate(db, "7777", memo="最初のメモ") is True
    db.commit()
    value = _get_judgment(db, "7777")
    assert value is not None
    assert value in _acceptable_today(db)


# ------------------------------------------------------- 一覧の行データ


def test_list_candidate_rows_include_judgment_and_keep_snap_date(db):
    _seed_candidate(db)
    _set_judgment(db, "7777", date(2026, 12, 1))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('7777', '2026-11-30', 1000, 990)"
    )
    db.commit()
    rows = list_candidate_rows(db)
    assert len(rows) == 1
    row = rows[0]
    column = _judgment_column(db)
    assert column in row, "一覧の行データに判断更新日が含まれていません"
    assert row[column] == date(2026, 12, 1)
    # 取得日列は表示から外すが、snap_date のデータ自体は保持する。
    assert row["snap_date"] == date(2026, 11, 30)


# ------------------------------------------------------- テンプレート


def _header_cells(html):
    thead = re.search(r"<thead>(.*?)</thead>", html, re.S)
    assert thead, "候補表の thead が見つかりません"
    return re.findall(r"<th[^>]*>([^<]*)</th>", thead.group(1))


def test_template_has_judgment_column_and_no_snap_date_column():
    html = (TEMPLATE.read_text(encoding="utf-8")
            + ROWS_TEMPLATE.read_text(encoding="utf-8"))
    headers = _header_cells(html)
    assert "判断更新日" in headers, f"判断更新日列がありません: {headers}"
    assert "取得日" not in headers, f"取得日列が残っています: {headers}"
    # 判断更新日はメモ列より後ろに置く。
    assert headers.index("判断更新日") > headers.index("メモ")
    # 共通ソートの対象（sortable）で、日付表示は .date クラス。
    assert re.search(
        r'<th class="sortable[^"]*"[^>]*>判断更新日</th>', html
    ), "判断更新日列が sortable になっていません"
    assert re.search(
        r'<td class="date">\{\{[^}]*判断|'
        r'<td class="date">\{\{[^}]*judgment',
        html,
    ) or "class=\"date\"" in html, "日付セルの .date クラスがありません"


def test_candidates_page_renders_judgment_date(client, db):
    _seed_candidate(db)
    _set_judgment(db, "7777", date(2026, 12, 1))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('7777', '2026-11-30', 1000, 990)"
    )
    db.commit()
    page = client.get("/candidates").text
    # 判断更新日が .date セルで1行表示される。
    assert '<td class="date">2026-12-01</td>' in page
    # 取得日（snap_date）のセルはもう表示されない。
    assert '<td class="date">2026-11-30</td>' not in page
    assert ">取得日<" not in page


def test_candidates_page_renders_dash_when_judgment_empty(client, db):
    _seed_candidate(db, policy=None, memo=None, target_price=None)
    page = client.get("/candidates").text
    assert "判断更新日" in page
    # 値が無ければ「―」を表示する。
    assert '<td class="date">―</td>' in page


# ------------------------------------------------------- DESIGN.md 用語


def _section12_bullets():
    text = DESIGN_MD.read_text(encoding="utf-8")
    section = text.split("## 12. 用語", 1)[1]
    return [b.strip() for b in re.split(r"\n- ", section)]


def test_design_registers_judgment_date_term():
    bullets = _section12_bullets()
    matched = [b for b in bullets if "判断更新日" in b]
    assert matched, "DESIGN.md 第12節に「判断更新日」が登録されていません"
    entry = matched[0]
    # 方針・メモ・希望購入価格のいずれかの変化＝投資判断の更新を
    # 表す日付、という意味で登録されていること。
    for word in ("方針", "メモ", "希望購入価格"):
        assert word in entry, (
            f"判断更新日の用語説明に「{word}」が含まれていません: {entry}"
        )


def test_design_no_longer_defines_candidate_price_date_as_snap_date():
    text = DESIGN_MD.read_text(encoding="utf-8")
    assert "購入候補の価格の日付は「取得日」" not in text, (
        "購入候補表から取得日列が無くなるため、DESIGN.md 第12節の"
        "旧エントリ「購入候補の価格の日付は『取得日』」は文言の整理"
        "（削除または書き換え）が必要です"
    )
