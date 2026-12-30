"""Issue #920 操作結果のダイアログを表示しない設定（E2Eスモーク）。

- 既定OFFでは成功結果ダイアログが従来どおり表示される。
- スイッチONでは追加・削除の成功が対象名入りのトーストになり、
  結果ダイアログは出ない。確認ダイアログは常時表示される。
- ONでもエラーとインポート結果のダイアログは表示される。
"""
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_message, dialog_ok, visible_dialog

SWITCH = "input.switch[name='hide_result_dialog']"
TOAST = ".toast"


def _add_broker(page, name):
    form = page.locator("#broker-form")
    form.locator("input[name='broker_name']").fill(name)
    form.locator("button[type='submit']").click()


def _turn_on(page, app_server):
    page.goto(app_server + "/settings?tab=general")
    switch = page.locator(SWITCH)
    expect(switch).not_to_be_checked()
    with page.expect_response(
            lambda r: r.request.method == "PUT"
            and "/api/v1/settings" in r.url):
        switch.click()
    expect(switch).to_be_checked()
    expect(page.locator(TOAST).last).to_have_text("保存しました")


def test_default_off_shows_result_dialog(page, app_server):
    page.goto(app_server + "/settings?tab=general")
    expect(page.locator("h2", has_text="操作")).to_be_visible()
    expect(page.locator(SWITCH)).not_to_be_checked()
    expect(page.locator("main")).to_contain_text(
        "追加・削除などの成功を知らせるダイアログを省略して"
        "トーストを表示します。確認とエラーのダイアログは"
        "表示されます。")
    _add_broker(page, "追加証券")
    expect(dialog_message(page)).to_have_text("追加証券 を追加しました。")
    dialog_ok(page).click()
    expect(page.locator("#brokers")).to_contain_text("追加証券")


def test_on_replaces_add_and_delete_result_with_toast(page, app_server):
    _turn_on(page, app_server)
    # 切り替えた直後の操作にも効く（再読み込みなし）。
    _add_broker(page, "トースト証券")
    expect(page.locator(TOAST).last).to_have_text(
        "トースト証券 を追加しました。")
    expect(visible_dialog(page)).to_have_count(0)
    expect(page.locator("#brokers")).to_contain_text("トースト証券")

    # 削除の確認ダイアログは常時表示され、結果だけトーストになる。
    page.locator("button[data-del-broker='トースト証券']").click()
    expect(dialog_message(page)).to_contain_text(
        "トースト証券 を証券会社から削除します。")
    dialog_danger(page).click()
    expect(page.locator(TOAST).last).to_have_text(
        "トースト証券 を削除しました。")
    expect(visible_dialog(page)).to_have_count(0)
    expect(page.locator("#brokers")).not_to_contain_text("トースト証券")

    # 再読み込み後もONが保持される。
    page.reload()
    expect(page.locator(SWITCH)).to_be_checked()


def test_on_still_shows_error_dialog(page, app_server):
    _turn_on(page, app_server)
    # 既存の証券会社名と重複する追加はエラーとして表示される。
    _add_broker(page, "テスト証券")
    expect(dialog_message(page)).to_be_visible()
    expect(page.locator("body > dialog.dlg .dlg-title").last).to_have_text(
        "追加できませんでした")
    dialog_ok(page).click()


def test_on_still_shows_import_result_dialog(page, app_server, tmp_path):
    _turn_on(page, app_server)
    csv_path = tmp_path / "holdings.csv"
    csv_path.write_text(
        "コード,口座,平均取得単価,株数\n1111,特定,800,100\n",
        encoding="utf-8")
    page.goto(app_server + "/")
    page.click("#holding-import-open")
    dlg = page.locator("#holding-import-dialog")
    expect(dlg).to_be_visible()
    dlg.locator("input[name=file]").set_input_files(str(csv_path))
    dlg.locator("input[name=code_col]").fill("コード")
    dlg.locator("input[name=account_type_col]").fill("口座")
    dlg.locator("input[name=avg_price_col]").fill("平均取得単価")
    dlg.locator("input[name=shares_col]").fill("株数")
    page.click("#holding-import-run")
    expect(page.locator("body > dialog.dlg .dlg-title").last).to_have_text(
        "インポート結果")
    expect(dialog_message(page)).to_contain_text("取り込み 1 件")
    dialog_ok(page).click()
