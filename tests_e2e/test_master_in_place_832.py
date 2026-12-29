"""Issue #832: 配当・優待マスタの追加・編集で再読み込みしないこと。

行の部分更新（/master/rows）の仕組みがありながら、書き込み後は
ページ全体を再読み込みしていた。その場で行だけ差し替え、件数・
編集ダイアログの初期値（EDITOR）・追加フォームの初期化も追随する
ことを固定する。
"""
from playwright.sync_api import expect

from helpers import dialog_ok


def test_master_add_edit_in_place(page, app_server):
    page.goto(app_server + "/master")
    expect(page.locator("#master tbody tr")).to_have_count(1)
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)

    # 追加: その場で行が増え、フォームは初期状態に戻る
    code_input = page.locator("#master-add-form input[name='code']")
    code_input.fill("3333")
    page.locator("#master-add-form select[name='benefit_status']").select_option("あり")
    submit = page.locator("#master-add-form button[type='submit']")
    expect(submit).to_be_enabled()
    submit.click()
    dialog_ok(page).click()
    expect(page.locator("#master tbody tr")).to_have_count(2)
    expect(page.locator("#mf-count")).to_have_text("データ数：2件")
    expect(code_input).to_have_value("")
    expect(submit).to_be_disabled()
    assert navs == [], navs

    # 編集: その場で優待内容が反映され、再度開いても初期値が追随する
    row = page.locator("#master tbody tr").filter(has_text="3333")
    row.locator("button[data-edit-benefit]").click()
    expect(page.locator("#master-edit-title")).to_contain_text("3333")
    desc = page.locator("dialog.dlg input.w-full").last
    desc.fill("優待X")
    page.locator("dialog.dlg .dlg-btns button",
                 has_text="保存").last.click()
    expect(row).to_contain_text("優待X")
    row.locator("button[data-edit-benefit]").click()
    expect(page.locator("dialog.dlg input.w-full").last).to_have_value(
        "優待X")
    page.locator("dialog.dlg .dlg-cancel").last.click()
    assert navs == [], navs
