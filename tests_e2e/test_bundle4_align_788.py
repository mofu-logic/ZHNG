"""Issue #788 束4: 型への寄せ（E2Eスモーク）。

費用画面の分類節に枠が無いこと、資産画面の保存エラーが
インラインエラー（枠＋薄赤地）で出て空のときは見えないこと、
サマリーの業種別グラフ容器が画面幅に追随し最小1280pxである
ことを実ブラウザで確認する。
"""
from playwright.sync_api import expect


def test_expenses_section_has_no_frame(page, app_server):
    page.goto(app_server + "/expenses")
    section = page.locator(".expense-section").first
    expect(section).to_be_visible()
    border = section.evaluate(
        "el => getComputedStyle(el).borderTopWidth")
    assert border == "0px", border


def test_assets_save_error_is_inline_error(page, app_server):
    page.goto(app_server + "/assets")
    error = page.locator("#assets-save-error")
    # 空のときは枠も見えない。
    expect(error).to_be_hidden()
    # 不正な金額で保存を試みると、枠付きで理由が出る。
    amount = page.locator(".asset-amount").first
    amount.fill("-1")
    amount.blur()
    expect(error).to_be_visible()
    expect(error).to_contain_text("入力内容が正しくありません")
    border = error.evaluate(
        "el => getComputedStyle(el).borderTopWidth")
    assert border == "1px", border


def test_summary_chart_container_width(page, app_server):
    page.goto(app_server + "/summary")
    canvas = page.locator("#industry-value-chart")
    if canvas.count() == 0:
        return
    container = canvas.locator("xpath=..")
    style = container.evaluate("el => el.getAttribute('style')")
    assert "width:100%" in style.replace(" ", ""), style
    assert "min-width:1280px" in style.replace(" ", ""), style
    # 銘柄名リンクは別タブで銘柄詳細を開く。
    links = page.locator('a[href^="/stocks/"]')
    for i in range(links.count()):
        assert links.nth(i).get_attribute("target") == "_blank"
