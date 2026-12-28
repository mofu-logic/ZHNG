"""Issue #501: 表示名とタブタイトルの操作スモーク。

実ブラウザで画面を開き、タブタイトルが
「FIRE資産管理 - 画面名」であることと、ヘッダーの表示名を
確認する。銘柄詳細は別タブで開いて銘柄が分かることも見る。
"""
from playwright.sync_api import expect


def test_tab_titles_and_header_name(page, app_server):
    for path, screen in (("/", "保有銘柄一覧"),
                         ("/summary", "サマリー"),
                         ("/settings", "設定")):
        page.goto(app_server + path)
        expect(page).to_have_title(f"FIRE資産管理 - {screen}")
        expect(page.locator(".logo")).to_have_text("FIRE資産管理")
    page.goto(app_server + "/")
    link = page.locator('a[href="/stocks/1111"]').first
    with page.expect_popup() as popup_info:
        link.click()
    popup = popup_info.value
    popup.wait_for_load_state()
    expect(popup).to_have_title(
        "FIRE資産管理 - 銘柄詳細：テスト電気（1111）")
    popup.close()
