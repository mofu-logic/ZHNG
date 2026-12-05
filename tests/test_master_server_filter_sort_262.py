"""Issue #262 単位E: 配当・優待マスタのフィルタとソートのサーバ側化。

仕様（合意済み）:
1. フィルタはサーバ側（DB）で絞り込み、GET /master/rows が
   条件に合う行フラグメント（<tr> 群）だけを返す。条件の意味は
   現行クライアント側フィルタと同じ:
   - dividend=1: 配当あり（dividend_forecast > 0）
   - benefit=1: 優待あり（benefit_status が「あり」）
   - held=1: 保有中のみ（holdings に行がある）
   複数条件は AND で組み合わせる。
2. ソートはサーバ側（DB）で行う。sort は列キー、dir は asc/desc。
   未指定・不正なキーは初期順（銘柄コード昇順）。
   数値列は生の値で並べる（1株配当は現行 data-v と同じく
   dividend_auto を優先し、無ければ dividend_forecast、どちらも
   無ければ 0。優待体感額は None を 0 扱い）。
   文字列列は C 照合（コードポイント順）で並べる。
3. ページ本体: 件数表示はツールバー行の左端に置く前提で、
   フィルタ行の外（表の直前）に置き、初期文言は標準の
   「データ数：〇〇件」。表は data-sort-mode="server" を持ち、
   ヘッダは data-sort に列キーを持つ。マスタのスクリプトに
   クライアント側の出し分け（行の display 切替）は残らない。
   行フラグメントにも編集ボタンが含まれる（部分更新後も編集が
   効くよう、ページ側はイベント委譲で受ける）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MASTER = REPO_ROOT / "web" / "app" / "templates" / "master.html"


def _seed(db):
    # code, name, dividend_forecast, dividend_auto, status, value, desc, held
    rows = [
        ("3001", "ガンマ", 40, 40, "あり", 5000, "クオカード", True),
        ("3002", "アルファ", 0, 0, "なし", 0, None, True),
        ("3003", "ベータ", 40, 10, "あり", 3000, "自社製品", False),
        ("3004", "デルタ", 40, None, "なし", 1000, "割引券", True),
        ("3005", "イプシロン", 0, 0, None, None, None, False),
    ]
    for code, name, fc, auto, status, value, desc, held in rows:
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto) VALUES (%s, %s, %s)",
            (code, fc, auto),
        )
        if status is not None:
            db.execute(
                "INSERT INTO benefits(code, benefit_status, benefit_value,"
                " benefit_desc) VALUES (%s, %s, %s, %s)",
                (code, status, value, desc),
            )
        if held:
            db.execute(
                "INSERT INTO holdings(code, account_type, avg_price, shares)"
                " VALUES (%s, '特定', 800, 100)",
                (code,),
            )
    db.commit()


def _codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


def _rows(client, **params):
    r = client.get("/master/rows", params=params)
    assert r.status_code == 200, r.text
    return _codes(r.text)


# ------------------------------------------------------------- フィルタ

def test_rows_no_params_returns_all_in_initial_order(client, db):
    _seed(db)
    assert _rows(client) == ["3001", "3002", "3003", "3004", "3005"]


def test_rows_dividend_filter_uses_forecast(client, db):
    _seed(db)
    # 配当ありは dividend_forecast > 0（3003 は auto=10 でも forecast=40）。
    assert _rows(client, dividend="1") == ["3001", "3003", "3004"]


def test_rows_benefit_filter(client, db):
    _seed(db)
    assert _rows(client, benefit="1") == ["3001", "3003"]


def test_rows_held_filter(client, db):
    _seed(db)
    assert _rows(client, held="1") == ["3001", "3002", "3004"]


def test_rows_combined_filters_are_and(client, db):
    _seed(db)
    assert _rows(client, dividend="1", held="1") == ["3001", "3004"]
    assert _rows(client, dividend="1", benefit="1", held="1") == ["3001"]
    assert _rows(client, benefit="1", held="1") == ["3001"]


def test_rows_fragment_is_clean_markup_with_edit_button(client, db):
    _seed(db)
    r = client.get("/master/rows")
    assert r.status_code == 200
    body = r.text.strip()
    assert body.startswith("<tr>"), body[:120]
    for leaked in ("data-dividend", "data-benefit=", "data-held"):
        assert leaked not in body, leaked
    assert 'data-edit-benefit="3001"' in body


# --------------------------------------------------------------- ソート

def test_rows_sort_code_and_name(client, db):
    _seed(db)
    assert _rows(client, sort="code", dir="desc") == [
        "3005", "3004", "3003", "3002", "3001"]
    assert _rows(client, sort="name", dir="asc") == [
        "3002", "3005", "3001", "3004", "3003"]


def test_rows_sort_benefit_status(client, db):
    _seed(db)
    # あり < なし < 未設定（コードポイント順、同値はコード昇順）。
    assert _rows(client, sort="benefit", dir="asc") == [
        "3001", "3003", "3002", "3004", "3005"]
    assert _rows(client, sort="benefit", dir="desc") == [
        "3005", "3002", "3004", "3001", "3003"]


def test_rows_sort_dividend_numeric_uses_auto_then_forecast(client, db):
    _seed(db)
    # 並べ替え値: 3001=40(auto), 3002=0, 3003=10(auto),
    # 3004=40(forecast, auto なし), 3005=0。同値はコード昇順。
    assert _rows(client, sort="dividend", dir="asc") == [
        "3002", "3005", "3003", "3001", "3004"]
    assert _rows(client, sort="dividend", dir="desc") == [
        "3001", "3004", "3003", "3002", "3005"]


def test_rows_sort_benefit_value_numeric(client, db):
    _seed(db)
    assert _rows(client, sort="benefit_value", dir="asc") == [
        "3002", "3005", "3004", "3003", "3001"]


def test_rows_sort_benefit_desc(client, db):
    _seed(db)
    # 空（3002/3005）< クオカード < 割引券 < 自社製品
    assert _rows(client, sort="benefit_desc", dir="asc") == [
        "3002", "3005", "3001", "3004", "3003"]


def test_rows_sort_invalid_falls_back_to_initial_order(client, db):
    _seed(db)
    assert _rows(client, sort="bogus", dir="asc") == [
        "3001", "3002", "3003", "3004", "3005"]
    assert _rows(client, sort="code", dir="bogus") == [
        "3001", "3002", "3003", "3004", "3005"]


def test_rows_combined_filter_and_sort(client, db):
    _seed(db)
    assert _rows(client, held="1", sort="dividend", dir="desc") == [
        "3001", "3004", "3002"]


# ---------------------------------------------------------- ページ本体

def test_master_count_is_standard_wording_outside_filters(client, db):
    _seed(db)
    page = client.get("/master").text
    assert "データ数：5件" in page
    filters = page[page.index('class="filters"'):page.index('id="master-add-form"')]
    assert 'id="mf-count"' not in filters, (
        "件数表示はフィルタ行に置かず、表のツールバー行の左端に置く"
    )
    assert 'id="mf-count"' in page


def test_master_table_marks_server_sort_with_column_keys(client, db):
    _seed(db)
    page = client.get("/master").text
    assert 'data-sort-mode="server"' in page
    for key in ("code", "name", "benefit", "dividend",
                "benefit_value", "benefit_desc"):
        assert f'data-sort="{key}"' in page, key


def test_master_script_has_no_client_side_row_toggling():
    src = MASTER.read_text(encoding="utf-8")
    assert "dataset.dividend" not in src
    assert "r.style.display" not in src
    assert "/master/rows" in src
    # 部分更新で行が差し替わっても編集ボタンが効くよう委譲で受ける。
    assert "closest('[data-edit-benefit]')" in src


def test_master_filtered_empty_note_kept(client, db):
    _seed(db)
    page = client.get("/master").text
    assert 'id="mf-empty"' in page
    assert "選択した条件に合う銘柄はありません。" in page
