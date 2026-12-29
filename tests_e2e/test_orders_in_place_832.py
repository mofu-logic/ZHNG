"""Issue #832: 注文と株式イベントの書き込みで再読み込みしないこと。

3表とも行の部分更新の仕組みがありながら、追加・取消し・削除・
訂正・約定・株式イベントの後はフィルタとタブをURLで引き継いで
ページ全体を再読み込みしていた（#773）。その場で3表の行を
差し替えればフィルタ・タブ・スクロールは自然に保たれる。
"""
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_ok


def test_orders_add_delete_in_place(page, app_server):
    page.goto(app_server + "/orders-and-stock-events")
    expect(page.locator("#buys tbody tr")).to_have_count(3)
    page.locator("#buys-status-filter").select_option("約定済")
    expect(page.locator("#buys tbody tr")).to_have_count(3)
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)

    # フィルタに合わない「注文中」の買い注文を追加する
    page.click("#buy-add-open")
    form = page.locator("#buy-form")
    form.locator("input[name='code']").fill("4444")
    form.locator("select[name='account_type']").select_option("特定")
    form.locator("select[name='broker']").select_option("テスト証券")
    form.locator("input[name='avg_price']").fill("1800")
    form.locator("input[name='shares']").fill("30")
    form.locator("input[name='order_start_date']").fill("2026-03-31")
    form.locator("button[type='submit']").click()
    dialog_ok(page).click()
    expect(page.locator("#buy-add-dialog")).to_be_hidden()
    expect(page.locator("#buys-status-filter")).to_have_value("約定済")
    expect(page.locator("#buys tbody tr")).to_have_count(3)
    assert navs == [], navs

    # フィルタを切り替えると追加分が見え、削除もその場で反映される
    page.locator("#buys-status-filter").select_option("注文中")
    expect(page.locator("#buys tbody tr")).to_have_count(1)
    row = page.locator("#buys tbody tr").filter(has_text="4444")
    row.locator("button[data-del]").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.locator("#buys tbody tr")).to_have_count(0)
    expect(page.locator("#buys-count")).to_have_text("データ数：0件")
    expect(page.locator("#buys-status-filter")).to_have_value("注文中")
    assert navs == [], navs
