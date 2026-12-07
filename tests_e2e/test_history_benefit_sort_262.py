"""Issue #262 単位G: 取引履歴・優待メモのサーバ側ソート（E2E）。

ソート・ソートクリアでページ全体を再読み込みせず、サーバから
返った行で表部分だけが差し替わることを実ブラウザで確認する。
件数表示はツールバー行の左端で標準文言「データ数：〇〇件」。
ソート状態は従来どおり表ごとに保存され、再表示で復元される。
部分更新で行が差し替わった後も、行のボタンが効く（イベント
委譲）ことも確認する。保有イベントの件数表示も標準文言に
寄っていることを確認する。

シード（tests_e2e/conftest.py）:
- 買い: 1111（単価800・約定日1/15）、2222（1500・2/20）、
  3333（2000・3/10）。初期順は約定日降順で 3333, 2222, 1111。
- 優待: 1111 は優待あり（保有あり）で優待メモの対象。
"""
import time

import psycopg
from playwright.sync_api import expect


def _wait_codes(page, selector, expected, timeout=5.0):
    deadline = time.monotonic() + timeout
    actual = []
    while True:
        cells = page.locator(selector)
        actual = [cells.nth(i).inner_text().split()[0]
                  for i in range(cells.count())]
        if actual == expected:
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    assert actual == expected, f"行順: 期待={expected} 実際={actual}"


def _buy_codes(page):
    return "#buys tbody td.code a"


def test_buys_sort_without_reload(page, app_server, db_url):
    page.goto(app_server + "/orders-and-stock-events")
    expect(page.locator("#buys tbody tr")).to_have_count(3)
    expect(page.locator("#panel-buy .fcount")).to_contain_text(
        "データ数：3件")
    _wait_codes(page, _buy_codes(page), ["3333", "2222", "1111"])

    page.evaluate("window.__no_reload_marker = 42")
    url_before = page.url
    header = page.locator("#buys thead th", has_text="買い単価")
    header.click()  # 昇順: 800, 1500, 2000
    _wait_codes(page, _buy_codes(page), ["1111", "2222", "3333"])
    header.click()  # 降順: 2000, 1500, 800
    _wait_codes(page, _buy_codes(page), ["3333", "2222", "1111"])
    expect(page.locator("#panel-buy .fcount")).to_contain_text(
        "データ数：3件")
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42


def test_buys_sort_clear_and_restore(page, app_server, db_url):
    page.goto(app_server + "/orders-and-stock-events")
    _wait_codes(page, _buy_codes(page), ["3333", "2222", "1111"])
    page.evaluate("window.__no_reload_marker = 7")
    header = page.locator("#buys thead th", has_text="買い単価")
    header.click()  # 昇順
    _wait_codes(page, _buy_codes(page), ["1111", "2222", "3333"])
    assert page.evaluate("window.__no_reload_marker") == 7

    # 保存されたソートは再表示（再読み込み）で復元される。
    page.reload()
    _wait_codes(page, _buy_codes(page), ["1111", "2222", "3333"])

    # ソートをクリアすると初期順（約定日降順）に戻り、保存も消える。
    page.locator("#panel-buy .tbltoolbar").get_by_role(
        "button", name="ソートをクリア", exact=True).click()
    _wait_codes(page, _buy_codes(page), ["3333", "2222", "1111"])
    page.reload()
    _wait_codes(page, _buy_codes(page), ["3333", "2222", "1111"])


def test_buys_exec_button_works_after_sort(page, app_server, db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO buy_lots(code, name, avg_price, shares,"
            " executed_shares, status, order_start_date) VALUES"
            " ('4444', 'ノート工業', 500, 10, 0, '注文中',"
            "  DATE '2026-04-01')")
        conn.commit()
    page.goto(app_server + "/orders-and-stock-events")
    header = page.locator("#buys thead th", has_text="買い単価")
    header.click()  # 昇順で先頭が 4444（500）になる
    _wait_codes(page, _buy_codes(page),
                ["4444", "1111", "2222", "3333"])
    row = page.locator("#buys tbody tr").filter(has_text="4444")
    row.locator("button[data-exec]").click()
    expect(page.locator("#exec-add-title")).to_contain_text(
        "約定を追加")
    expect(page.locator("#exec-add-overlay")).to_be_visible()


def _add_sales(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO sales(code, name, sell_price, sell_shares,"
            " executed_shares, order_start_date, executed_date,"
            " status) VALUES"
            " ('1111', 'テスト電気', 900, 10, 10,"
            "  DATE '2026-02-01', DATE '2026-02-03', '約定済'),"
            " ('2222', 'サンプル食品', 1700, 20, 20,"
            "  DATE '2026-03-01', DATE '2026-03-02', '約定済')")
        conn.commit()


def test_sales_sort_without_reload(page, app_server, db_url):
    _add_sales(db_url)
    page.goto(app_server + "/orders-and-stock-events")
    page.locator("button.tab[data-tab='sell']").click()
    expect(page.locator("#sales tbody tr")).to_have_count(2)
    expect(page.locator("#panel-sell .fcount")).to_contain_text(
        "データ数：2件")
    # 初期順は注文日降順: 2222, 1111。
    _wait_codes(page, "#sales tbody td.code a", ["2222", "1111"])
    page.evaluate("window.__no_reload_marker = 3")
    header = page.locator("#sales thead th", has_text="売り単価")
    header.click()  # 昇順: 900, 1700
    _wait_codes(page, "#sales tbody td.code a", ["1111", "2222"])
    assert page.evaluate("window.__no_reload_marker") == 3


def _add_stock_events(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO holding_events(code, account_type, kind,"
            " source_type, event_date, broker, ratio) VALUES"
            " ('1111', '特定', 'ratio', 'manual',"
            "  DATE '2026-02-01', 'A証券', 2)")
        conn.execute(
            "INSERT INTO holding_events(code, account_type, kind,"
            " source_type, event_date, broker, delta_shares, price)"
            " VALUES ('2222', '特定', 'other_acquisition', 'manual',"
            "  DATE '2026-01-15', 'A証券', 10, 500)")
        conn.commit()


def test_stock_events_sort_without_reload(page, app_server, db_url):
    _add_stock_events(db_url)
    page.goto(app_server + "/orders-and-stock-events")
    page.locator("button.tab[data-tab='stock-events']").click()
    expect(page.locator("#stock-events tbody tr")).to_have_count(2)
    expect(page.locator(
        "#panel-stock-events .fcount")).to_contain_text(
        "データ数：2件")
    # 初期順は発生日昇順: 2222（1/15）, 1111（2/1）。
    _wait_codes(page, "#stock-events tbody td.code a",
                ["2222", "1111"])
    page.evaluate("window.__no_reload_marker = 5")
    header = page.locator("#stock-events thead th", has_text="発生日")
    header.click()  # 昇順（初期順と同じ）
    _wait_codes(page, "#stock-events tbody td.code a",
                ["2222", "1111"])
    header.click()  # 降順
    _wait_codes(page, "#stock-events tbody td.code a",
                ["1111", "2222"])
    assert page.evaluate("window.__no_reload_marker") == 5


def _add_benefit_memos(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "UPDATE benefits SET shareholder_no = 'S-2',"
            " deadline_1 = DATE '2026-05-01' WHERE code = '1111'")
        conn.execute(
            "INSERT INTO benefits(code, benefit_status,"
            " shareholder_no, deadline_1) VALUES"
            " ('2222', 'あり', 'S-3', DATE '2026-06-01'),"
            " ('3333', 'あり', 'S-1', DATE '2026-04-01')"
            " ON CONFLICT(code) DO UPDATE SET"
            " benefit_status = EXCLUDED.benefit_status,"
            " shareholder_no = EXCLUDED.shareholder_no,"
            " deadline_1 = EXCLUDED.deadline_1")
        conn.commit()


def test_benefit_memos_sort_without_reload(page, app_server, db_url):
    _add_benefit_memos(db_url)
    page.goto(app_server + "/benefit-memos")
    expect(page.locator("#benefit-memos tbody tr")).to_have_count(3)
    expect(page.locator(".fcount")).to_contain_text("データ数：3件")
    _wait_codes(page, "#benefit-memos tbody td.code a",
                ["1111", "2222", "3333"])
    page.evaluate("window.__no_reload_marker = 9")
    url_before = page.url
    header = page.locator(
        "#benefit-memos thead th", has_text="株主番号")
    header.click()  # 昇順: S-1(3333), S-2(1111), S-3(2222)
    _wait_codes(page, "#benefit-memos tbody td.code a",
                ["3333", "1111", "2222"])
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 9

    # 差し替え後も編集ボタンが効く（イベント委譲）。
    row = page.locator("#benefit-memos tbody tr").filter(
        has_text="3333")
    row.locator("button[data-edit-memo]").click()
    expect(page.locator(".dlg-title")).to_contain_text("3333")


def test_holding_events_count_wording(page, app_server, db_url):
    _add_stock_events(db_url)
    page.goto(app_server + "/holding-events")
    expect(page.locator(".fcount")).to_contain_text("データ数：0件")
    page.locator("#he-code").select_option("1111")
    expect(page.locator(".fcount")).to_contain_text("データ数：1件")
