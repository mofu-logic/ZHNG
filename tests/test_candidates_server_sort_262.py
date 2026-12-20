"""Issue #262 単位F: 購入候補のソートのサーバ側化。

仕様（合意済み）:
1. 購入候補画面にはフィルタは無い（現行に絞り込み UI は存在しない）。
   本単位の対象は表ソートと件数表示だけとする。
2. ソートはサーバ側（DB）で行う。GET /candidates/rows が条件に合う
   行フラグメント（<tr> 群）だけを返す。sort は列キー、dir は asc/desc。
   未指定・不正なキーは初期順（登録順＝added_at, code）。
   ソート可能な列は現行の14列のまま:
   code / name / benefit / close_price / change / dividend /
   dividend_yield / per / pbr / equity_ratio / policy / memo /
   target_price / judgment。
   数値列は生の値で並べる（現行の data-v と同じ規則:
   現在値はスナップショットの最新終値、無ければ 0。前日比は change_pct（無ければ 0）。その他の数値列も
   None を 0 扱い）。文字列列は C 照合（コードポイント順）で並べ、
   優待は benefits 行が無い銘柄を表示どおり「未設定」として並べる。
   判断更新日は表示どおり、無い行は「―」として並べる。
   同値はコード昇順で安定させる。
3. ページ本体: 件数表示はツールバー行の左端に置く前提で表の直前に
   置き、文言は標準の「データ数：〇〇件」（現行の「登録件数」は
   残さない）。表は data-sort-mode="server" を持ち、ヘッダは
   data-sort に列キーを持つ。行フラグメントにも編集・削除ボタンが
   含まれ、ページ側はイベント委譲で受ける（部分更新後も効く）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CANDIDATES = REPO_ROOT / "web" / "app" / "templates" / "candidates.html"

# code, name, benefit, close, prev, div, yield, per, pbr, equity,
# policy, memo, target, judgment, added_seq
_ROWS = [
    ("4001", "ガンマ", "あり", 1000, 900, 40, 4.0, 10, 1.0, 50,
     "配当", "メモB", 900, "2026-02-01", 2),
    ("4002", "アルファ", "なし", 2000, 2100, 0, 0, 20, 2.0, 30,
     "値上がり", "メモA", 2500, "2026-01-15", 4),
    ("4003", "ベータ", "あり", 1500, 1500, 40, 2.67, 15, 1.5, 40,
     "優待", None, None, None, 1),
    ("4004", "デルタ", None, None, None, None, None, None, None, None,
     None, "メモC", 400, "2026-03-01", 5),
    ("4005", "イプシロン", "廃止", 800, 1000, 20, 2.5, 5, 0.8, 60,
     "配当・優待", "メモA", 700, "2026-01-20", 3),
]

INITIAL_ORDER = ["4003", "4001", "4005", "4002", "4004"]


def _seed(db):
    for (code, name, benefit, close, prev, div, yld, per, pbr, eq,
         policy, memo, target, judgment, seq) in _ROWS:
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO candidates(code, added_at, memo,"
            " target_price, judgment_updated_on) VALUES"
            " (%s, '2026-01-01 10:00:00+09'::timestamptz"
            " + (%s || ' days')::interval, %s, %s, %s)",
            (code, seq, memo, target, judgment),
        )
        if policy is not None:
            db.execute(
                "INSERT INTO stock_judgments(code, policy)"
                " VALUES (%s, %s)",
                (code, policy),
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
                " prev_close, dividend_forecast, dividend_yield, per, pbr,"
                " equity_ratio) VALUES (%s, '2026-04-01', %s, %s, %s, %s,"
                " %s, %s, %s)",
                (code, close, prev, div, yld, per, pbr, eq),
            )
        else:
            # 終値だけあるスナップショット（指標なし）が現在値になる。
            db.execute(
                "INSERT INTO daily_snapshots(code, snap_date, close_price)"
                " VALUES (%s, '2026-04-01', 500)",
                (code,),
            )
    db.commit()


def _codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


def _rows(client, **params):
    r = client.get("/candidates/rows", params=params)
    assert r.status_code == 200, r.text
    return _codes(r.text)


# --------------------------------------------------------------- ソート

def test_rows_no_params_returns_all_in_initial_order(client, db):
    _seed(db)
    assert _rows(client) == INITIAL_ORDER


def test_rows_sort_code(client, db):
    _seed(db)
    assert _rows(client, sort="code", dir="asc") == [
        "4001", "4002", "4003", "4004", "4005"]
    assert _rows(client, sort="code", dir="desc") == [
        "4005", "4004", "4003", "4002", "4001"]


def test_rows_sort_name(client, db):
    _seed(db)
    assert _rows(client, sort="name", dir="asc") == [
        "4002", "4005", "4001", "4004", "4003"]


def test_rows_sort_benefit_status(client, db):
    _seed(db)
    # あり < なし < 廃止 < 未設定（行なし）（コードポイント順、同値はコード昇順）。
    assert _rows(client, sort="benefit", dir="asc") == [
        "4001", "4003", "4002", "4005", "4004"]
    assert _rows(client, sort="benefit", dir="desc") == [
        "4004", "4005", "4002", "4001", "4003"]


def test_rows_sort_close_price_uses_latest_close(client, db):
    _seed(db)
    # 4004 は終値だけのスナップショットの 500 が現在値。
    assert _rows(client, sort="close_price", dir="asc") == [
        "4004", "4005", "4001", "4003", "4002"]


def test_rows_sort_change_uses_change_pct(client, db):
    _seed(db)
    # 前日比(%): 4005=-20, 4002=-4.76, 4003=0, 4004=0（前日終値なし）, 4001=11.11
    assert _rows(client, sort="change", dir="asc") == [
        "4005", "4002", "4003", "4004", "4001"]
    assert _rows(client, sort="change", dir="desc") == [
        "4001", "4003", "4004", "4002", "4005"]


def test_rows_sort_numeric_snapshot_columns(client, db):
    _seed(db)
    assert _rows(client, sort="dividend", dir="asc") == [
        "4002", "4004", "4005", "4001", "4003"]
    assert _rows(client, sort="dividend_yield", dir="asc") == [
        "4002", "4004", "4005", "4003", "4001"]
    assert _rows(client, sort="per", dir="asc") == [
        "4004", "4005", "4001", "4003", "4002"]
    assert _rows(client, sort="pbr", dir="asc") == [
        "4004", "4005", "4001", "4003", "4002"]
    assert _rows(client, sort="equity_ratio", dir="asc") == [
        "4004", "4002", "4003", "4001", "4005"]


def test_rows_sort_policy_and_memo(client, db):
    _seed(db)
    assert _rows(client, sort="policy", dir="asc") == [
        "4004", "4002", "4003", "4001", "4005"]
    assert _rows(client, sort="memo", dir="asc") == [
        "4003", "4002", "4005", "4001", "4004"]


def test_rows_sort_target_price(client, db):
    _seed(db)
    assert _rows(client, sort="target_price", dir="asc") == [
        "4003", "4004", "4005", "4001", "4002"]


def test_rows_sort_judgment_date(client, db):
    _seed(db)
    # 日付なし（4003）は表示どおり「―」として並ぶ（数字より後ろ）。
    assert _rows(client, sort="judgment", dir="asc") == [
        "4002", "4005", "4001", "4004", "4003"]
    assert _rows(client, sort="judgment", dir="desc") == [
        "4003", "4004", "4001", "4005", "4002"]


def test_rows_sort_invalid_falls_back_to_initial_order(client, db):
    _seed(db)
    assert _rows(client, sort="bogus", dir="asc") == INITIAL_ORDER
    assert _rows(client, sort="code", dir="bogus") == [
        "4001", "4002", "4003", "4004", "4005"]


def test_rows_fragment_is_clean_markup_with_row_buttons(client, db):
    _seed(db)
    r = client.get("/candidates/rows")
    assert r.status_code == 200
    body = r.text.strip()
    assert body.startswith("<tr>"), body[:120]
    assert 'data-edit-candidate="4001"' in body
    assert 'data-del-candidate="4001"' in body


# ---------------------------------------------------------- ページ本体

def test_page_count_is_standard_wording(client, db):
    _seed(db)
    page = client.get("/candidates").text
    assert "データ数：5件" in page
    assert "登録件数" not in page
    assert 'id="cand-count"' in page


def test_page_initial_order_is_registration_order(client, db):
    _seed(db)
    page = client.get("/candidates").text
    assert _codes(page) == INITIAL_ORDER


def test_page_table_marks_server_sort_with_column_keys(client, db):
    _seed(db)
    page = client.get("/candidates").text
    assert 'data-sort-mode="server"' in page
    for key in ("code", "name", "benefit", "close_price", "change",
                "dividend", "dividend_yield", "per", "pbr",
                "equity_ratio", "policy", "memo", "target_price",
                "judgment"):
        assert f'data-sort="{key}"' in page, key


def test_page_script_uses_rows_endpoint_and_delegation():
    src = CANDIDATES.read_text(encoding="utf-8")
    assert "/candidates/rows" in src
    # 部分更新で行が差し替わっても編集・削除ボタンが効くよう委譲で受ける。
    assert "closest('[data-edit-candidate]')" in src
    assert "closest('[data-del-candidate]')" in src
