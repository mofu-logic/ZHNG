"""注文と株式イベントの3表の銘柄名リンク化（Issue #772）のテスト。

仕様（Issue #772 本文が正）:
- 注文と株式イベント画面の3表（買い注文 orders_buys_rows.html／
  売り注文 orders_sales_rows.html／株式イベント
  orders_stock_events_rows.html）の銘柄名を、銘柄詳細画面
  /stocks/{code} へのリンクにする。
- 形は既存画面（保有銘柄一覧 dashboard_rows.html、購入候補
  candidates_rows.html、AIスクリーニング ai_screening_rows.html）
  と同じ:
  <a href="/stocks/{{ code }}" target="_blank" rel="noopener">
  <span class="name">{{ name or '' }}</span></a>（別タブ）。
- 銘柄コード列の外部リンク（code_link マクロ）は現行どおり残す。
  株式イベント表は同一セル内のコード外部リンク＋銘柄名なので、
  銘柄名部分だけをリンク化する。
- 初期表示（GET /orders-and-stock-events）と行フラグメント
  （buys/rows・sales/rows・stock-events/rows）の両方で一貫すること
  （行はサーバ側で組み立てて差し替える方式のため）。

Red の見込み（実装前の現行コード）:
- 3表とも銘柄名は <span class="name"> のプレーンテキストで
  リンクが無いため、銘柄名リンクのテストは「リンクが無い」と
  いう仕様未達として失敗する。コード外部リンク不変のテストは
  従来どおりで合格する想定。
"""
from bs4 import BeautifulSoup

BUY = ("5001", "買いテスト")
SALE = ("6001", "売りテスト")
EVENT = ("7001", "イベントテスト")


def _seed(db):
    db.execute(
        "INSERT INTO buy_lots(code, name, shares, executed_shares, status)"
        " VALUES (%s, %s, 100, 0, '注文中')",
        BUY,
    )
    db.execute(
        "INSERT INTO sales(code, name, sell_shares, executed_shares, status)"
        " VALUES (%s, %s, 100, 0, '注文中')",
        SALE,
    )
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        EVENT,
    )
    db.execute(
        "INSERT INTO holding_events(code, account_type, kind, source_type,"
        " event_date, ratio) VALUES (%s, '特定', 'ratio', 'manual',"
        " '2026-02-01', 2)",
        (EVENT[0],),
    )
    db.commit()


def _row_for(html, code):
    for tr in BeautifulSoup(html, "html.parser").find_all("tr"):
        if code in str(tr):
            return tr
    raise AssertionError(f"銘柄コード {code} の行がありません")


def _assert_name_link(html, code, name):
    row = _row_for(html, code)
    links = [
        a for a in row.find_all("a") if a.get_text(strip=True) == name
    ]
    assert links, f"{code} の銘柄名 {name!r} がリンクになっていません"
    a = links[0]
    assert a.get("href") == f"/stocks/{code}", a
    assert a.get("target") == "_blank", a
    assert "noopener" in (a.get("rel") or []), a
    # 既存画面と同じ形: リンクの中に span.name で銘柄名が入る。
    span = a.find("span", class_="name")
    assert span is not None, a
    assert span.get_text(strip=True) == name, a


def _assert_code_external_link(html, code):
    row = _row_for(html, code)
    links = [
        a for a in row.find_all("a")
        if a.get("href") == f"https://finance.yahoo.co.jp/quote/{code}"
    ]
    assert links, f"{code} のコード外部リンクがありません"
    a = links[0]
    assert a.get_text(strip=True) == code, a
    assert a.get("target") == "_blank", a
    assert "noopener" in (a.get("rel") or []), a


# ---------------------------------------------------------- 行フラグメント

def test_buy_rows_name_is_stock_detail_link(client, db):
    _seed(db)
    r = client.get("/orders-and-stock-events/buys/rows")
    assert r.status_code == 200, r.text[:400]
    _assert_name_link(r.text, *BUY)
    _assert_code_external_link(r.text, BUY[0])


def test_sale_rows_name_is_stock_detail_link(client, db):
    _seed(db)
    r = client.get("/orders-and-stock-events/sales/rows")
    assert r.status_code == 200, r.text[:400]
    _assert_name_link(r.text, *SALE)
    _assert_code_external_link(r.text, SALE[0])


def test_stock_event_rows_name_is_stock_detail_link(client, db):
    _seed(db)
    r = client.get("/orders-and-stock-events/stock-events/rows")
    assert r.status_code == 200, r.text[:400]
    _assert_name_link(r.text, *EVENT)
    _assert_code_external_link(r.text, EVENT[0])


# ---------------------------------------------------------- 初期表示

def test_page_name_is_stock_detail_link(client, db):
    _seed(db)
    page = client.get("/orders-and-stock-events")
    assert page.status_code == 200, page.text[:400]
    for code, name in (BUY, SALE, EVENT):
        _assert_name_link(page.text, code, name)
        _assert_code_external_link(page.text, code)
