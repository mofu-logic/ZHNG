"""優待メモ画面の列構成とフィルタ「配達待ちのみ」。

もとは表示する回の選択・期限の注意タグの是正テストだったが、
単一レコード化（Issue #625）でその前提は無くなった。残る意図
（列の整理と、サーバ側フィルタ）だけを現行仕様
（docs/screens/benefit-memos.md）に合わせて残す。単一レコードの
振る舞いそのものは test_benefit_single_record_625.py が正。
"""
import re

from conftest import seed_stock_holding

EXPECTED_HEADERS = [
    "銘柄", "株主番号", "型", "申込書が届いた日", "申込期限",
    "優待品が届いた日", "申込状態", "メモ", "",
]


def _seed_target(db, code="1001", name="優待銘柄"):
    seed_stock_holding(db, code=code, name=name, benefit=5000)


def _set_memo(client, code, **fields):
    r = client.put(f"/api/v1/benefit-memos/{code}", json=fields)
    assert r.status_code == 200, r.text


def _rows_html(client, **params):
    r = client.get("/benefit-memos/rows", params=params)
    assert r.status_code == 200, r.text
    return r.text


def _codes_in(html):
    return re.findall(r"quote/(\d{4})", html)


def _table_headers(page):
    m = re.search(
        r'<table id="benefit-memos".*?<thead>(.*?)</thead>',
        page, flags=re.S)
    assert m, "優待メモの表が見つかりません"
    return [re.sub(r"<[^>]+>", "", th).strip()
            for th in re.findall(r"<th[^>]*>(.*?)</th>", m.group(1))]


def test_page_headers_are_the_new_column_set(client, db):
    _seed_target(db)
    page = client.get("/benefit-memos").text
    assert _table_headers(page) == EXPECTED_HEADERS


def test_page_has_no_removed_columns(client, db):
    _seed_target(db)
    page = client.get("/benefit-memos").text
    table = re.search(
        r'<table id="benefit-memos".*?</table>', page, flags=re.S
    ).group(0)
    # 権利確定・次に届く見込み・口座／証券会社は出さない（#625）。
    for label in ("権利確定", "次に届く", "見込み", "口座", "証券会社",
                  "期限2", "ステータス"):
        assert label not in table, label


# ------------------------------------------- フィルタ「配達待ちのみ」

def _seed_waiting_matrix(db, client):
    _seed_target(db, code="1001", name="配達待ち銘柄")
    _set_memo(client, "1001", benefit_type="申込型",
              application_status="配達待ち", memo="牛肉を注文")
    _seed_target(db, code="1002", name="通常銘柄")
    _set_memo(client, "1002", benefit_type="申込型",
              application_status="未申込", memo="カタログ選び")
    _seed_target(db, code="1003", name="配達待ち銘柄2")
    _set_memo(client, "1003", application_status="配達待ち")


def test_filter_waiting_only_returns_waiting_rows(client, db):
    _seed_waiting_matrix(db, client)
    html = _rows_html(client, waiting="1")
    assert _codes_in(html) == ["1001", "1003"]


def test_filter_absent_returns_all_rows(client, db):
    _seed_waiting_matrix(db, client)
    assert _codes_in(_rows_html(client)) == ["1001", "1002", "1003"]
    assert _codes_in(_rows_html(client, waiting="")) == [
        "1001", "1002", "1003"]


def test_filter_waiting_combines_with_sort(client, db):
    _seed_waiting_matrix(db, client)
    html = _rows_html(client, waiting="1", sort="code", dir="desc")
    assert _codes_in(html) == ["1003", "1001"]


def test_page_has_waiting_filter_control(client, db):
    _seed_target(db)
    page = client.get("/benefit-memos").text
    assert "配達待ちのみ" in page
    # フィルタはチェックボックスで切り替え、変更で /benefit-memos/rows
    # を waiting パラメタ付きで取得して差し替える（部分更新）。
    assert re.search(
        r'<input[^>]*type="checkbox"[^>]*>', page) is not None
    assert "/benefit-memos/rows" in page
    assert "waiting" in page
