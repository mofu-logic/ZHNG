"""Issue #883: メニュー名変更の操作スモーク。

実ブラウザでサイドメニューの「資産と収入」「費用と税金」を
クリックして遷移し、タブタイトルと画面見出しが追随している
ことを確認する。
"""
from playwright.sync_api import expect


def test_menu_rename_navigation_and_titles(page, app_server):
    page.goto(app_server + "/summary")
    assets_link = page.locator('#sidebar a[href="/assets"]')
    expenses_link = page.locator('#sidebar a[href="/expenses"]')
    expect(assets_link).to_have_attribute("title", "資産と収入")
    expect(assets_link.locator(".side-label")).to_have_text("資産と収入")
    expect(expenses_link).to_have_attribute("title", "費用と税金")
    expect(expenses_link.locator(".side-label")).to_have_text("費用と税金")

    assets_link.click()
    expect(page).to_have_url(app_server + "/assets")
    expect(page).to_have_title("FIRE資産管理 - 資産と収入")
    expect(page.locator("h1")).to_have_text("資産と収入")

    page.locator('#sidebar a[href="/expenses"]').click()
    expect(page).to_have_url(app_server + "/expenses")
    expect(page).to_have_title("FIRE資産管理 - 費用と税金")
    expect(page.locator("h1")).to_have_text("費用と税金")

    page.goto(app_server + "/asset-trend-graph")
    expect(page.locator('label[for="edit-asset"]')).to_have_text(
        "資産と収入")
