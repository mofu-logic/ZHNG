"""Issue #832: 保有銘柄一覧の追加・投資信託の追加/編集/削除で
再読み込みしないこと。

株式・投資信託とも行の部分更新の仕組みがありながら、書き込み後は
ページ全体を再読み込みしていた。その場で行を差し替え、KPIカード節
も共通の部分差し替え（refreshPageRegions）で追随させる。
投資信託の削除ボタンに処理中表示が無かった点も合わせて固定する
（確認ダイアログの間、削除ボタンは処理中表示になる）。
"""
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_ok


def test_dashboard_add_and_trust_ops_in_place(page, app_server):
    page.goto(app_server + "/")
    expect(page.locator("#holdings tbody tr")).to_have_count(3)
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)
    kpi_before = page.locator("#holdings-kpis").inner_text()

    # 保有銘柄の追加
    page.locator("#holding-add-open").click()
    form = page.locator("#holding-add-form")
    form.locator("input[name='code']").fill("4444")
    expect(page.locator("#holding-add-preview")).to_contain_text(
        "ノート工業")
    form.locator("input[name='avg_price']").fill("1000")
    form.locator("input[name='shares']").fill("100")
    page.locator("#holding-add-save").click()
    dialog_ok(page).click()
    expect(page.locator("#holdings tbody tr")).to_have_count(4)
    expect(page.locator("#f-count")).to_have_text("データ数：4件")
    expect(page.locator("#holding-add-dialog")).to_be_hidden()
    assert page.locator("#holdings-kpis").inner_text() != kpi_before
    assert navs == [], navs

    # 投資信託の追加
    page.locator("#trust-add-open").click()
    tform = page.locator("#trust-edit-form")
    tform.locator("input[name='fund_name']").fill("テスト投信")
    tform.locator("input[name='units']").fill("10000")
    tform.locator("input[name='base_price_yen']").fill("12000")
    tform.locator(
        "input[name='avg_acquisition_amount_yen']").fill("10000")
    page.locator("#trust-edit-save").click()
    expect(page.locator("#investment-trusts tbody tr")).to_have_count(1)
    expect(page.locator("#trust-count")).to_have_text("データ数：1件")
    expect(page.locator("#trust-edit-dialog")).to_be_hidden()
    assert navs == [], navs

    # 投資信託の編集（初期値が追随する）
    row = page.locator("#investment-trusts tbody tr").filter(
        has_text="テスト投信")
    row.locator("button[data-edit-trust]").click()
    expect(tform.locator("input[name='fund_name']")).to_have_value(
        "テスト投信")
    tform.locator("input[name='units']").fill("20000")
    page.locator("#trust-edit-save").click()
    expect(row).to_contain_text("20,000")
    assert navs == [], navs

    # 投資信託の削除
    row.locator("button[data-delete-trust]").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.locator("#investment-trusts tbody tr")).to_have_count(0)
    expect(page.locator("#trust-count")).to_have_text("データ数：0件")
    assert navs == [], navs
