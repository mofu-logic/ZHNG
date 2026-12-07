"""Issue #262 単位G: 優待メモのソートのサーバ側化と件数表示、
および保有イベントの件数文言の共通仕様への寄せ。

仕様（合意済み）:
1. 優待メモ表について、現行のクライアント側ソートをサーバ側で
   並べ替えて部分更新で差し替える方式に変える。エンドポイントは
   GET /benefit-memos/rows（sort は列キー、dir は asc/desc、
   未指定・不正なキーは初期順＝銘柄コード昇順、不正な dir は asc）。
2. ソート可能な列は是正後の8列（銘柄コード／銘柄名／株主番号／
   期限／配達待ち／ステータス／申込書到着日／優待品到着日）。
   すべて文字列列で、表示テキストで並べる: 日付なしは空文字列、
   配達待ちは「〇／―」、ステータスはホバー表示と同じ先頭20字＋
   「…」への切り詰め後の文字列。統合された日付列（期限／申込書
   到着日／優待品到着日）のキー名は deadline / form_arrival /
   item_arrival とし、並べ替えの基準値は表示する回の値とする
   （是正で削除された deadline_2 等のキーと「優待」列のキーは
   無くなり、不正なキーとして初期順にフォールバックする）。
   照合はコードポイント順、同値は銘柄コード昇順で安定。
3. 件数表示: ツールバー行の左端に置く前提で表の直前に置き、
   文言は標準の「データ数：〇〇件」。
4. ページ本体: 表は data-sort-mode="server"、ヘッダは data-sort、
   行の編集ボタンはイベント委譲で受ける。
5. 保有イベント画面の件数表示は標準文言「データ数：〇〇件」に
   寄せる（フィルタ自体は移行済みなので触らない）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MEMOS = REPO_ROOT / "web" / "app" / "templates" / "benefit_memos.html"

# code, name, benefit, shareholder_no, deadline_1, deadline_2,
# waiting, status, form_1, form_2, item_1, item_2
_ROWS = [
    ("8001", "ガンマ", "あり", "S-2", "2026-05-01", None,
     True, "メモB", "2026-01-10", None, "2026-02-01", None),
    ("8002", "アルファ", "あり", "S-1", "2026-04-01", "2026-06-01",
     False, "メモA", "2026-01-05", "2026-01-06", "2026-01-20",
     "2026-01-21"),
    ("8003", "ベータ", "廃止", None, None, "2026-03-01",
     False, None, None, None, None, None),
    ("8004", "デルタ", "あり", "S-1", "2026-04-01", None,
     True, "あ" * 25, None, None, None, None),
]

INITIAL = ["8001", "8002", "8003", "8004"]


def _seed(db):
    for (code, name, benefit, no, d1, d2, waiting, status,
         f1, f2, i1, i2) in _ROWS:
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES"
            " (%s, %s, '東証')", (code, name))
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price,"
            " shares) VALUES (%s, '特定', 1000, 10)", (code,))
        db.execute(
            "INSERT INTO benefits(code, benefit_status,"
            " shareholder_no, deadline_1, deadline_2,"
            " delivery_waiting, handling_status, form_arrival_1,"
            " form_arrival_2, item_arrival_1, item_arrival_2)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (code, benefit, no, d1, d2, waiting, status,
             f1, f2, i1, i2))
    db.commit()


def _rows(client, **params):
    r = client.get("/benefit-memos/rows", params=params)
    assert r.status_code == 200, r.text
    return re.findall(r"quote/(\d{4})", r.text)


def test_rows_no_params_returns_initial_order(client, db):
    _seed(db)
    assert _rows(client) == INITIAL


def test_rows_sort_code_and_name(client, db):
    _seed(db)
    assert _rows(client, sort="code", dir="desc") == [
        "8004", "8003", "8002", "8001"]
    assert _rows(client, sort="name", dir="asc") == [
        "8002", "8001", "8004", "8003"]


def test_rows_sort_shareholder_no(client, db):
    _seed(db)
    # '' < S-1（同値はコード昇順）< S-2。
    assert _rows(client, sort="shareholder_no", dir="asc") == [
        "8003", "8002", "8004", "8001"]


def test_rows_sort_deadlines(client, db):
    _seed(db)
    # 統合された「期限」列は表示する回の期限で並べる。シードの
    # 期限はすべて過去のため、表示する回は期限の遅い方になる:
    # 8001=2026-05-01（1回目のみ）、8002=2026-06-01（2回目）、
    # 8003=2026-03-01（2回目のみ）、8004=2026-04-01（1回目のみ）。
    assert _rows(client, sort="deadline", dir="asc") == [
        "8003", "8004", "8001", "8002"]
    # 削除された列のキーは不正なキーとして初期順に落ちる。
    assert _rows(client, sort="deadline_2", dir="asc") == INITIAL


def test_rows_sort_delivery_waiting(client, db):
    _seed(db)
    # '―'（U+2015）< '〇'（U+3007）。
    assert _rows(client, sort="delivery_waiting", dir="asc") == [
        "8002", "8003", "8001", "8004"]


def test_rows_sort_status_uses_truncated_text(client, db):
    _seed(db)
    # '' < あ…（25字のステータスは先頭20字＋…で並べる）< メモA < メモB。
    assert _rows(client, sort="status", dir="asc") == [
        "8003", "8004", "8002", "8001"]


def test_rows_sort_benefit_key_removed(client, db):
    _seed(db)
    # 「優待」列の削除に伴い benefit キーも無くなり、不正なキー
    # として初期順（銘柄コード昇順）にフォールバックする。
    assert _rows(client, sort="benefit", dir="asc") == INITIAL


def test_rows_sort_arrival_dates(client, db):
    _seed(db)
    # 統合された到着日列も表示する回の値で並べる。表示する回は
    # 期限のテストと同じ（8001=1回目、8002=2回目、8003=2回目、
    # 8004=1回目）: 申込書到着日は 8001=2026-01-10、
    # 8002=2026-01-06、8003・8004 は無し。優待品到着日は
    # 8001=2026-02-01、8002=2026-01-21、8003・8004 は無し。
    assert _rows(client, sort="form_arrival", dir="asc") == [
        "8003", "8004", "8002", "8001"]
    assert _rows(client, sort="item_arrival", dir="asc") == [
        "8003", "8004", "8002", "8001"]


def test_rows_sort_invalid_falls_back(client, db):
    _seed(db)
    assert _rows(client, sort="bogus", dir="asc") == INITIAL
    assert _rows(client, sort="code", dir="bogus") == INITIAL


def test_rows_fragment_has_edit_button(client, db):
    _seed(db)
    body = client.get("/benefit-memos/rows").text.strip()
    assert body.startswith("<tr>"), body[:120]
    assert 'data-edit-memo="8001"' in body


# ---------------------------------------------------------- ページ本体

def test_page_count_is_standard_wording(client, db):
    _seed(db)
    page = client.get("/benefit-memos").text
    assert "データ数：4件" in page
    assert 'id="memo-count"' in page


def test_page_table_marks_server_sort_with_column_keys(client, db):
    _seed(db)
    page = client.get("/benefit-memos").text
    assert 'data-sort-mode="server"' in page
    # 是正（docs/screens/benefit-memos.md）で優待・期限2・
    # 申込書到着日2・優待品到着日2の列が表から無くなるため、
    # それらのキーは要求しない。統合された日付列のソートキー名は
    # 仕様で未定のため、変わらない列のキーだけを固定する。
    for key in ("code", "name", "shareholder_no",
                "delivery_waiting", "status"):
        assert f'data-sort="{key}"' in page, key


def test_page_script_uses_rows_endpoint_and_delegation():
    src = MEMOS.read_text(encoding="utf-8")
    assert "/benefit-memos/rows" in src
    assert "closest('[data-edit-memo]')" in src


# ------------------------------------------------------- 保有イベント

def test_holding_events_count_is_standard_wording(client, db):
    page = client.get("/holding-events").text
    assert 'id="he-count"' in page
    assert "データ数：0件" in page
    assert "件表示" not in page
    assert "データ数：" in page.split('id="he-count"')[1][:200]
