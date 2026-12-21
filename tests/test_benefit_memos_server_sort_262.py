"""Issue #262 単位G: 優待メモのソートのサーバ側化と件数表示、
および保有イベントの件数文言の共通仕様への寄せ。

単一レコード化（Issue #625）後の列構成に合わせた形:
1. 優待メモ表はサーバ側で並べ替えて部分更新で差し替える。
   エンドポイントは GET /benefit-memos/rows（sort は列キー、
   dir は asc/desc、未指定・不正なキーは初期順＝銘柄コード
   昇順、不正な dir は asc）。
2. ソート可能な列は銘柄（code）／株主番号／型／申込書が届いた日／
   申込期限／優待品が届いた日／申込状態／メモ。すべて文字列列で、
   表示テキストで並べる: 日付なし・未設定は空文字列、メモは
   ホバー表示と同じ先頭20字＋「…」への切り詰め後の文字列。
   キー名は新項目名（benefit_type / form_arrival_dates /
   application_deadline / item_arrival_dates / application_status /
   memo 等）。旧キー（deadline / delivery_waiting / status 等）は
   不正なキーとして初期順にフォールバックする。照合は
   コードポイント順、同値は銘柄コード昇順で安定。
3. 件数表示: ツールバー行の左端に置く前提で表の直前に置き、
   文言は標準の「データ数：〇〇件」。
4. ページ本体: ヘッダは data-sort、行の編集ボタンはイベント
   委譲で受ける。
5. 保有イベント画面の件数表示は標準文言「データ数：〇〇件」に
   寄せる（フィルタ自体は移行済みなので触らない）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MEMOS = REPO_ROOT / "web" / "app" / "templates" / "benefit_memos.html"

# code, name, benefit, shareholder_no, benefit_type,
# form_arrival_dates, application_deadline, item_arrival_dates,
# application_status, memo
_ROWS = [
    ("8001", "ガンマ", "あり", "S-2", "申込型",
     ["2026-01-10"], "2026-05-01", ["2026-02-01"], "配達待ち", "メモB"),
    ("8002", "アルファ", "あり", "S-1", "申込型",
     ["2026-01-06"], "2026-06-01", ["2026-01-21"], "未申込", "メモA"),
    ("8003", "ベータ", "廃止", None, "自動送付型",
     [], "2026-03-01", [], None, None),
    ("8004", "デルタ", "あり", "S-1", "申込型",
     [], "2026-04-01", [], "配達待ち", "あ" * 25),
]

INITIAL = ["8001", "8002", "8003", "8004"]


def _seed(db):
    for row in _ROWS:
        code, name = row[0], row[1]
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES"
            " (%s, %s, '東証')", (code, name))
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price,"
            " shares) VALUES (%s, '特定', 1000, 10)", (code,))
        db.execute(
            "INSERT INTO benefits(code, benefit_status,"
            " shareholder_no, benefit_type, form_arrival_dates,"
            " application_deadline, item_arrival_dates,"
            " application_status, memo)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (row[0], row[2], row[3], row[4], row[5],
             row[6], row[7], row[8], row[9]))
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
    # 申込期限で並べる: 8003=2026-03-01、8004=2026-04-01、
    # 8001=2026-05-01、8002=2026-06-01。
    assert _rows(client, sort="application_deadline", dir="asc") == [
        "8003", "8004", "8001", "8002"]
    # 旧キー（統合列・2回目スロット）は不正なキーとして初期順。
    assert _rows(client, sort="deadline", dir="asc") == INITIAL
    assert _rows(client, sort="deadline_2", dir="asc") == INITIAL


def test_rows_sort_benefit_type_and_application_status(client, db):
    _seed(db)
    # 型: 申込型（申 U+7533）< 自動送付型（自 U+81EA）。
    assert _rows(client, sort="benefit_type", dir="asc") == [
        "8001", "8002", "8004", "8003"]
    # 申込状態: '' < 未申込（未 U+672A）< 配達待ち（配 U+914D、
    # 同値はコード昇順）。
    assert _rows(client, sort="application_status", dir="asc") == [
        "8003", "8002", "8001", "8004"]
    # 旧キーは不正なキーとして初期順に落ちる。
    assert _rows(client, sort="delivery_waiting", dir="asc") == INITIAL
    assert _rows(client, sort="status", dir="asc") == INITIAL


def test_rows_sort_memo_uses_truncated_text(client, db):
    _seed(db)
    # '' < あ…（25字のメモは先頭20字＋…で並べる）< メモA < メモB。
    assert _rows(client, sort="memo", dir="asc") == [
        "8003", "8004", "8002", "8001"]


def test_rows_sort_benefit_key_removed(client, db):
    _seed(db)
    # 「優待」列の削除に伴い benefit キーも無くなり、不正なキー
    # として初期順（銘柄コード昇順）にフォールバックする。
    assert _rows(client, sort="benefit", dir="asc") == INITIAL


def test_rows_sort_arrival_dates(client, db):
    _seed(db)
    # 申込書が届いた日: 8001=2026-01-10、8002=2026-01-06、
    # 8003・8004 は無し。優待品が届いた日: 8001=2026-02-01、
    # 8002=2026-01-21、8003・8004 は無し。
    assert _rows(client, sort="form_arrival_dates", dir="asc") == [
        "8003", "8004", "8002", "8001"]
    assert _rows(client, sort="item_arrival_dates", dir="asc") == [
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
    # 単一レコード化（Issue #625）後の列キー。銘柄列はコードで
    # 並べる。
    for key in ("code", "shareholder_no", "benefit_type",
                "form_arrival_dates", "application_deadline",
                "item_arrival_dates", "application_status", "memo"):
        assert f'data-sort="{key}"' in page, key


def test_page_script_uses_rows_endpoint_and_delegation():
    src = MEMOS.read_text(encoding="utf-8")
    assert "/benefit-memos/rows" in src
    assert "closest('[data-edit-memo]')" in src
