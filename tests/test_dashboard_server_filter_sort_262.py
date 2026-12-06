"""Issue #262 単位D: 保有株一覧のフィルタとソートのサーバ側化。

仕様（合意済み）:
1. フィルタはサーバ側（DB）で絞り込み、GET /holdings/rows が
   条件に合う行フラグメント（<tr> 群）だけを返す。条件の意味は
   現行クライアント側フィルタと同じ:
   - q: 銘柄名・コードの部分一致（大文字小文字を区別しない）
   - policy: 方針の部分（・区切り）単位の一致。policy_match=any は
     いずれか1つ含む、all はすべて含む。未選択なら絞らない。
     方針が空の行は1つでも選択されれば常に落ちる。
   - account: 口座区分の完全一致
   - pnl: pos=含み益（損益>=0、価格未取得は0扱いで pos）、neg=含み損
   - 利回り: yield_type（ynow/ybuy/ybnow）で選んだ利回り（%換算）が
     yield_min 以上・yield_max 以下。空欄は条件にしない。
2. ソートはサーバ側（DB）で行う。sort は列キー、dir は asc/desc。
   未指定・不正なキーは初期順（銘柄コード、口座区分）。
   数値列は生の値で並べる（価格未取得は0扱い＝現行 data-v と同じ）。
3. ページ本体: 件数表示はツールバー行の左端に置く前提で、
   フィルタ行の外（追加ボタンの後・表の直前）に置き、初期文言は
   標準の「データ数：〇〇件」。表は data-sort-mode="server" を持ち、
   ヘッダは data-sort に列キーを持つ。ダッシュボードのスクリプトに
   クライアント側の出し分け（行の display 切替）は残らない。
"""
import re
from pathlib import Path

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = REPO_ROOT / "web" / "app" / "templates" / "dashboard.html"
BASE = REPO_ROOT / "web" / "app" / "templates" / "base.html"


def _seed(db):
    seed_settings(db)
    rows = [
        # code, name, account, broker, avg, shares, price, div, benefit
        ("1111", "アルファ工業", "特定", "A証券", 800, 100, 1000, 40, 5000),
        ("2222", "ベータ食品", "NISA", "B証券", 1500, 200, 1200, 30, 0),
        ("3333", "ガンマ薬品", "特定", "A証券", 500, 50, 500, 0, 0),
    ]
    for code, name, account, broker, avg, shares, price, div, benefit in rows:
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO holdings(code, account_type, broker, avg_price,"
            " shares) VALUES (%s, %s, %s, %s, %s)",
            (code, account, broker, avg, shares),
        )
        db.execute(
            "INSERT INTO price_points(code, captured_at, price)"
            " VALUES (%s, now(), %s)",
            (code, price),
        )
        db.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto) VALUES (%s, %s, %s)",
            (code, div, div),
        )
        db.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES (%s, 'あり', %s)",
            (code, benefit),
        )
    db.execute(
        "INSERT INTO stock_judgments(code, policy) VALUES"
        " ('1111', '配当・優待'), ('2222', '値上がり')"
    )
    db.commit()


def _codes(fragment):
    return re.findall(r'<td class="code">.*?>(\d{4})<', fragment, re.S)


def _rows(client, **params):
    r = client.get("/holdings/rows", params=params)
    assert r.status_code == 200, r.text
    return _codes(r.text)


# ------------------------------------------------------------- フィルタ

def test_rows_no_params_returns_all_in_initial_order(client, db):
    _seed(db)
    assert _rows(client) == ["1111", "2222", "3333"]


def test_rows_search_matches_name_and_code(client, db):
    _seed(db)
    assert _rows(client, q="ベータ") == ["2222"]
    assert _rows(client, q="222") == ["2222"]
    assert _rows(client, q="工業") == ["1111"]
    # LIKE のメタ文字はリテラルとして扱う（従来の部分一致と同じ）。
    assert _rows(client, q="%") == []
    assert _rows(client, q="_") == []


def test_rows_account_filter(client, db):
    _seed(db)
    assert _rows(client, account="NISA") == ["2222"]
    assert _rows(client, account="特定") == ["1111", "3333"]


def test_rows_pnl_filter_zero_is_positive(client, db):
    _seed(db)
    assert _rows(client, pnl="pos") == ["1111", "3333"]
    assert _rows(client, pnl="neg") == ["2222"]


def test_rows_policy_any_and_all(client, db):
    _seed(db)
    assert _rows(client, policy=["配当"]) == ["1111"]
    assert _rows(client, policy=["値上がり"]) == ["2222"]
    assert _rows(client, policy=["配当", "値上がり"],
                 policy_match="any") == ["1111", "2222"]
    assert _rows(client, policy=["配当", "値上がり"],
                 policy_match="all") == []
    assert _rows(client, policy=["配当", "優待"],
                 policy_match="all") == ["1111"]


def test_rows_yield_range_filters(client, db):
    _seed(db)
    # y_now: 1111=4.0%, 2222=2.5%, 3333=0%
    assert _rows(client, yield_type="ynow", yield_min="3") == ["1111"]
    assert _rows(client, yield_type="ynow", yield_max="3") == ["2222", "3333"]
    # y_buy: 1111=5.0%, 2222=2.0%, 3333=0%
    assert _rows(client, yield_type="ybuy", yield_min="4") == ["1111"]
    # yb_now: 1111=9.0%, others lower
    assert _rows(client, yield_type="ybnow", yield_min="5") == ["1111"]


def test_rows_fragment_is_clean_markup(client, db):
    # 回帰防止（レビューで発見）: 行テンプレートから旧クライアント
    # フィルタ用の data 属性を外す際、Jinja 式の途中でタグが切れて
    # 式の断片が本文に漏れたことがある。フラグメントは <tr> から
    # 始まり、式の断片や旧属性を含まないこと。
    _seed(db)
    r = client.get("/holdings/rows")
    assert r.status_code == 200
    body = r.text.strip()
    assert body.startswith("<tr>"), body[:120]
    for leaked in ("data-ynow", "data-ybuy", "data-ybnow",
                   "data-search", "data-policy", "else 'neg'"):
        assert leaked not in body, leaked
    page = client.get("/").text
    assert "data-ynow" not in page and "else 'neg'" not in page


def test_rows_combined_filter_and_sort(client, db):
    _seed(db)
    assert _rows(client, account="特定", sort="shares",
                 dir="desc") == ["1111", "3333"]


# --------------------------------------------------------------- ソート

def test_rows_sort_shares_numeric(client, db):
    _seed(db)
    assert _rows(client, sort="shares", dir="asc") == ["3333", "1111", "2222"]
    assert _rows(client, sort="shares", dir="desc") == ["2222", "1111", "3333"]


def test_rows_sort_value_and_pnl_numeric(client, db):
    _seed(db)
    # 評価額: 1111=100000, 2222=240000, 3333=25000
    assert _rows(client, sort="value", dir="desc") == ["2222", "1111", "3333"]
    # 損益: 1111=20000, 2222=-60000, 3333=0
    assert _rows(client, sort="pnl", dir="asc") == ["2222", "3333", "1111"]


def test_rows_sort_code_desc_and_invalid_falls_back(client, db):
    _seed(db)
    assert _rows(client, sort="code", dir="desc") == ["3333", "2222", "1111"]
    assert _rows(client, sort="bogus", dir="asc") == ["1111", "2222", "3333"]
    assert _rows(client, sort="shares", dir="bogus") == ["3333", "1111", "2222"]


# ---------------------------------------------------------- ページ本体

def test_dashboard_count_is_standard_wording_outside_filters(client, db):
    _seed(db)
    page = client.get("/").text
    assert "データ数：3件" in page
    filters = page[page.index('class="filters"'):page.index('id="holding-add-open"')]
    assert 'id="f-count"' not in filters, (
        "件数表示はフィルタ行に置かず、表のツールバー行の左端に置く"
    )
    assert 'id="f-count"' in page


def test_dashboard_table_marks_server_sort_with_column_keys(client, db):
    _seed(db)
    page = client.get("/").text
    assert 'data-sort-mode="server"' in page
    for key in ("code", "name", "account", "broker", "cur_price",
                "avg_price", "shares", "value", "pnl", "pnl_ratio",
                "y_buy", "y_now", "div_amt", "benefit", "yb_now",
                "policy", "purchase_date", "judgment_on", "funding"):
        assert f'data-sort="{key}"' in page, key


def test_dashboard_script_has_no_client_side_row_toggling():
    src = DASHBOARD.read_text(encoding="utf-8")
    assert "dataset.search" not in src
    assert "r.style.display" not in src
    assert "/holdings/rows" in src


def test_base_shared_sort_defers_to_server_for_marked_tables():
    # Updated for #288 PR-3: every sortable table is server-sorted,
    # so the shared script no longer branches on the sort mode; it
    # dispatches the server-sort events unconditionally.
    src = BASE.read_text(encoding="utf-8")
    assert "server-sort" in src
    for event in ("server-sort-change", "server-sort-clear",
                  "server-sort-restore"):
        assert event in src, event
