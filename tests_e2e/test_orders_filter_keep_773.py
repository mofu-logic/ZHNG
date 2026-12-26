"""Issue #773: 注文追加後も約定状態フィルタが維持される（E2Eスモーク）。

買い・売りともフィルタ「約定済」を設定した状態で「注文中」の
注文を追加し、結果ダイアログを閉じた後の再読み込みでも
フィルタ選択値と絞り込み結果（追加分は表示されない）が
維持されることを実ブラウザで確認する。

シード（tests_e2e/conftest.py）: 買い注文3件（すべて約定済）、
売り注文0件、4444 ノート工業（保有なし・追加対象）、
証券会社「テスト証券」。
"""
from playwright.sync_api import expect

from helpers import dialog_message, dialog_ok

BUY_ROWS = "#buys tbody tr"
SALE_ROWS = "#sales tbody tr"


def test_buy_and_sell_add_keep_status_filters(page, app_server):
    page.goto(app_server + "/orders-and-stock-events")
    expect(page.locator(BUY_ROWS)).to_have_count(3)

    # 買い・売りともフィルタ「約定済」を設定する。
    page.locator("#buys-status-filter").select_option("約定済")
    expect(page.locator(BUY_ROWS)).to_have_count(3)
    page.locator(".tab[data-tab='sell']").click()
    page.locator("#sales-status-filter").select_option("約定済")
    expect(page.locator(SALE_ROWS)).to_have_count(0)
    page.locator(".tab[data-tab='buy']").click()

    # 「注文中」の買い注文を追加する（フィルタ条件に合わない）。
    page.click("#buy-add-open")
    form = page.locator("#buy-form")
    form.locator("input[name='code']").fill("4444")
    form.locator("select[name='account_type']").select_option("特定")
    form.locator("select[name='broker']").select_option("テスト証券")
    form.locator("input[name='avg_price']").fill("1800")
    form.locator("input[name='shares']").fill("30")
    form.locator("input[name='order_start_date']").fill("2026-03-31")
    # 約定状態は初期値「注文中」のまま。
    form.locator("button[type='submit']").click()
    expect(dialog_message(page)).to_have_text(
        "4444 ノート工業 の買い注文を追加しました。")
    dialog_ok(page).click()

    # 再読み込み後もフィルタが維持され、追加分は表示されない。
    expect(page.locator("#buys-status-filter")).to_have_value("約定済")
    expect(page.locator("#sales-status-filter")).to_have_value("約定済")
    expect(page.locator(BUY_ROWS)).to_have_count(3)
    expect(page.locator("#buys-count")).to_have_text("データ数：3件")

    # フィルタを切り替えると追加分が見える（追加自体は成功）。
    page.locator("#buys-status-filter").select_option("注文中")
    expect(page.locator(BUY_ROWS)).to_have_count(1)
    expect(page.locator(BUY_ROWS).filter(has_text="4444")).to_have_count(1)
    page.locator("#buys-status-filter").select_option("約定済")
    expect(page.locator(BUY_ROWS)).to_have_count(3)

    # 「注文中」の売り注文を追加しても、売りフィルタが維持される。
    page.locator(".tab[data-tab='sell']").click()
    page.click("#sell-add-open")
    form = page.locator("#sell-form")
    form.locator("input[name='code']").fill("4444")
    form.locator("select[name='account_type']").select_option("特定")
    form.locator("select[name='broker']").select_option("テスト証券")
    form.locator("input[name='sell_price']").fill("1900")
    form.locator("input[name='sell_shares']").fill("10")
    form.locator("input[name='order_start_date']").fill("2026-04-01")
    form.locator("button[type='submit']").click()
    expect(dialog_message(page)).to_have_text(
        "4444 ノート工業 の売り注文を追加しました。")
    dialog_ok(page).click()

    # 売りタブのまま、両フィルタとも維持され、追加分は表示されない。
    expect(page.locator("#panel-sell")).to_be_visible()
    expect(page.locator("#sales-status-filter")).to_have_value("約定済")
    expect(page.locator("#buys-status-filter")).to_have_value("約定済")
    expect(page.locator(SALE_ROWS)).to_have_count(0)
    page.locator("#sales-status-filter").select_option("注文中")
    expect(page.locator(SALE_ROWS)).to_have_count(1)
    expect(page.locator(SALE_ROWS).filter(has_text="4444")).to_have_count(1)
