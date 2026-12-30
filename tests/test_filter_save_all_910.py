"""全フィルタ値保持（#910）のテスト。

未保存だった画面（注文と株式イベント・配当・優待マスタ・
優待メモ・動作ログ・部品見本）も、既存方式（表ごと Cookie
filter_<表id>・初期描画復元・「フィルタをクリア」で消去・
URL明示指定が保存値より優先）で保存・復元する。
"""
import re
from pathlib import Path
from urllib.parse import quote, urlencode

from conftest import seed_dividend, seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"


def _cookie(params):
    return quote(urlencode(params, doseq=True), safe="")


def _codes(page, tbody_id):
    tbody = page.split(f'id="{tbody_id}"')[1].split("</tbody>")[0]
    return re.findall(r"quote/(\d{4})", tbody)


# ---------------------------------------------------------- 注文

def _seed_orders(db):
    db.execute(
        "INSERT INTO buy_lots(code, name, shares, executed_shares,"
        " status) VALUES"
        " ('5001', 'テスト5001', 100, 100, '約定済'),"
        " ('5002', 'テスト5002', 100, 0, '注文中')")
    db.execute(
        "INSERT INTO sales(code, name, sell_shares, executed_shares,"
        " status) VALUES"
        " ('6001', 'テスト6001', 100, 100, '約定済'),"
        " ('6002', 'テスト6002', 100, 0, '注文中')")
    db.commit()


def test_orders_initial_render_uses_saved_filters(client, db):
    _seed_orders(db)
    client.cookies.set("filter_buys", _cookie([("status", "注文中")]))
    client.cookies.set("filter_sales", _cookie([("status", "約定済")]))
    page = client.get("/orders-and-stock-events").text
    assert _codes(page, "buys-tbody") == ["5002"]
    assert _codes(page, "sales-tbody") == ["6001"]
    assert 'id="buys-count">データ数：1件' in page
    assert 'id="sales-count">データ数：1件' in page


def test_orders_url_query_takes_priority_over_saved(client, db):
    _seed_orders(db)
    client.cookies.set("filter_buys", _cookie([("status", "注文中")]))
    client.cookies.set("filter_sales", _cookie([("status", "注文中")]))
    page = client.get("/orders-and-stock-events",
                      params={"buys_status": "約定済"}).text
    # URL明示指定は買いだけを上書きし、売りは保存値のまま。
    assert _codes(page, "buys-tbody") == ["5001"]
    assert _codes(page, "sales-tbody") == ["6002"]


def test_orders_invalid_saved_status_falls_back(client, db):
    _seed_orders(db)
    client.cookies.set("filter_buys", _cookie([("status", "bogus")]))
    page = client.get("/orders-and-stock-events").text
    assert sorted(_codes(page, "buys-tbody")) == ["5001", "5002"]


# ---------------------------------------------------------- マスタ

def _seed_master(db):
    seed_settings(db)
    for code, dividend, held in (("3001", 40, True),
                                 ("3002", 0, True),
                                 ("3003", 10, False)):
        db.execute("INSERT INTO stocks(code, name, market)"
                   " VALUES (%s, %s, '東証')", (code, f"銘柄{code}"))
        seed_dividend(db, code, dividend)
        db.execute("INSERT INTO benefits(code, benefit_status)"
                   " VALUES (%s, 'あり')", (code,))
        if held:
            db.execute("INSERT INTO holdings(code, account_type,"
                       " avg_price, shares) VALUES (%s, '特定', 800, 100)",
                       (code,))
    db.commit()


def test_master_initial_render_uses_saved_filter(client, db):
    _seed_master(db)
    client.cookies.set("filter_master", _cookie([("held", "1")]))
    page = client.get("/master").text
    assert _codes(page, "master-tbody") == ["3001", "3002"]
    assert 'id="mf-count">データ数：2件' in page
    # 入力欄にも復元され、編集ダイアログの初期値は全件分ある
    # （クリア後に現れる行も編集できる）。
    assert 'id="mf-held" checked' in page
    assert '"3003"' in page.split("const EDITOR =")[1].split(";")[0]


def test_master_saved_filter_zero_rows_shows_empty_note(client, db):
    _seed_master(db)
    client.cookies.set("filter_master",
                       _cookie([("benefit_status", "なし")]))
    page = client.get("/master").text
    assert _codes(page, "master-tbody") == []
    assert 'id="mf-count">データ数：0件' in page
    # 母集団はあるので「まだありません」ではなく空状態を出す。
    assert 'id="mf-none-note" hidden' in page
    empty = re.search(r'<div class="note[^"]*" id="mf-empty">', page)
    assert empty and "is-hidden" not in empty.group(0)


def test_master_invalid_saved_benefit_status_falls_back(client, db):
    _seed_master(db)
    client.cookies.set("filter_master",
                       _cookie([("benefit_status", "bogus"),
                                ("dividend", "0")]))
    page = client.get("/master").text
    assert _codes(page, "master-tbody") == ["3001", "3002", "3003"]
    assert 'id="mf-dividend" checked' not in page


def test_master_url_query_takes_priority_over_saved(client, db):
    _seed_master(db)
    client.cookies.set("filter_master", _cookie([("held", "1")]))
    page = client.get("/master", params={"dividend": "1"}).text
    assert _codes(page, "master-tbody") == ["3001", "3003"]


# ---------------------------------------------------------- 優待メモ

def _seed_memos(db):
    seed_settings(db)
    for code, status in (("8001", "配達待ち"), ("8002", "未申込")):
        db.execute("INSERT INTO stocks(code, name, market)"
                   " VALUES (%s, %s, '東証')", (code, f"銘柄{code}"))
        db.execute("INSERT INTO holdings(code, account_type,"
                   " avg_price, shares) VALUES (%s, '特定', 1000, 10)",
                   (code,))
        db.execute("INSERT INTO benefits(code, benefit_status,"
                   " application_status) VALUES (%s, 'あり', %s)",
                   (code, status))
    db.commit()


def test_benefit_memos_initial_render_uses_saved_filter(client, db):
    _seed_memos(db)
    client.cookies.set("filter_benefit-memos",
                       _cookie([("waiting", "1")]))
    page = client.get("/benefit-memos").text
    assert _codes(page, "benefit-memos-tbody") == ["8001"]
    assert 'id="memo-count">データ数：1件' in page
    assert 'id="memo-waiting" checked' in page
    # 編集ダイアログの初期値は全件分ある。
    assert '"8002"' in page.split("const EDITOR =")[1].split(";")[0]


def test_benefit_memos_url_query_takes_priority_over_saved(client, db):
    _seed_memos(db)
    client.cookies.set("filter_benefit-memos",
                       _cookie([("waiting", "1")]))
    page = client.get("/benefit-memos", params={"waiting": "0"}).text
    assert _codes(page, "benefit-memos-tbody") == ["8001", "8002"]
    assert 'id="memo-waiting" checked' not in page


# ---------------------------------------------------------- ログ

def _seed_logs(db):
    seed_settings(db)
    for body, severity, number in (("app.started", "INFO", 9),
                                   ("fetch.failed", "ERROR", 17)):
        db.execute("INSERT INTO app_logs(ts, severity,"
                   " severity_number, body, attributes)"
                   " VALUES (now(), %s, %s, %s, '{}'::jsonb)",
                   (severity, number, body))
    db.commit()


def test_logs_initial_render_uses_saved_filter(client, db):
    _seed_logs(db)
    client.cookies.set("filter_logs",
                       _cookie([("severity", "ERROR"),
                                ("q", "failed")]))
    page = client.get("/logs").text
    assert "fetch.failed" in page and "app.started" not in page
    assert 'value="failed"' in page.split('id="logs-q"')[1][:120]
    assert 'value="ERROR" selected' in page


def test_logs_url_query_takes_priority_over_saved(client, db):
    _seed_logs(db)
    client.cookies.set("filter_logs",
                       _cookie([("severity", "ERROR")]))
    page = client.get("/logs", params={"q": "started"}).text
    assert "app.started" in page and "fetch.failed" not in page


def test_logs_invalid_saved_severity_falls_back(client, db):
    _seed_logs(db)
    client.cookies.set("filter_logs",
                       _cookie([("severity", "BOGUS")]))
    page = client.get("/logs").text
    assert "app.started" in page and "fetch.failed" in page
    assert 'value="" selected' in page


# ---------------------------------------------------------- 部品見本

def test_catalog_initial_render_uses_saved_filter(client, db):
    seed_settings(db)
    client.cookies.set("filter_catalog-table",
                       _cookie([("q", "トヨタ")]))
    page = client.get("/component-catalog").text
    tbody = page.split('id="catalog-tbody"')[1].split("</tbody>")[0]
    assert "7203" in tbody and "6758" not in tbody
    assert 'value="トヨタ"' in page.split('id="catalog-q"')[1][:120]


def test_catalog_url_query_takes_priority_over_saved(client, db):
    seed_settings(db)
    client.cookies.set("filter_catalog-table",
                       _cookie([("q", "トヨタ")]))
    page = client.get("/component-catalog",
                      params={"q": "ソニー"}).text
    tbody = page.split('id="catalog-tbody"')[1].split("</tbody>")[0]
    assert "6758" in tbody and "7203" not in tbody


# ---------------------------------------------------------- 配線

def test_all_filter_screens_have_save_wiring_and_clear_button():
    """フィルタのある全画面に保存配線とクリアボタンがある。"""
    for name in ("dashboard.html", "candidates.html",
                 "ai_screening.html", "orders.html", "master.html",
                 "benefit_memos.html", "logs.html",
                 "component_catalog.html"):
        text = (TEMPLATES / name).read_text()
        assert "saveFilterCookie" in text, name
        assert "フィルタをクリア" in text, name
    # 注文は買い・売りの表ごとにクリアボタンを持つ。
    orders = (TEMPLATES / "orders.html").read_text()
    assert orders.count("フィルタをクリア") >= 2
