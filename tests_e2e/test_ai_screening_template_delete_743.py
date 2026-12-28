"""AIスクリーニングのテンプレート削除の操作スモーク（Issue #743）。

削除がリストへ即反映されること、未選択時は削除ボタンが無効化
されること、削除後もスクリーニング内容欄の入力が残ることを
実ブラウザで固定する。
"""

from playwright.sync_api import expect

from helpers import dialog_danger, dialog_message, dialog_ok, dialog_title


def _save_template(page, name):
    page.click("#screening-template-save")
    dialog = page.locator("body > dialog.dlg[open]").last
    expect(dialog.locator(".dlg-title")).to_have_text(
        "テンプレートを保存する")
    dialog.locator("input[type='text']").fill(name)
    with page.expect_response(
            lambda r: "/api/v1/ai-screening-request-templates" in r.url
            and r.request.method == "POST") as resp_info:
        dialog.locator(".dlg-btns button:not(.dlg-cancel)").click()
    assert resp_info.value.status == 201


def test_screening_template_delete(page, app_server):
    page.goto(app_server + "/ai-screening")
    delete_btn = page.locator("#screening-template-delete")
    # 未選択時は隠さず無効化
    expect(delete_btn).to_be_visible()
    expect(delete_btn).to_have_text("削除")
    expect(delete_btn).to_be_disabled()

    # テンプレートを保存すると選択中になり、削除が有効になる
    page.fill("#screening-request", "配当の持続性を評価してください")
    _save_template(page, "配当の持続性")
    expect(page.locator(
        "#screening-template option:checked")).to_have_text("配当の持続性")
    expect(delete_btn).to_be_enabled()

    # 確認ダイアログでキャンセルすると消えない
    delete_btn.click()
    expect(dialog_title(page)).to_have_text("テンプレートを削除しますか？")
    expect(dialog_message(page)).to_have_text(
        "「配当の持続性」を削除します。"
        "削除したテンプレートは元に戻せません。")
    page.locator("body > dialog.dlg .dlg-cancel").last.click()
    expect(page.locator("#screening-template option")).to_have_count(2)
    expect(delete_btn).to_be_enabled()

    # 削除すると結果ダイアログが出て、リストへすぐ反映される
    delete_btn.click()
    expect(dialog_title(page)).to_have_text("テンプレートを削除しますか？")
    with page.expect_response(
            lambda r: "/api/v1/ai-screening-request-templates/" in r.url
            and r.request.method == "DELETE") as resp_info:
        dialog_danger(page).click()
    assert resp_info.value.status == 204
    expect(dialog_title(page)).to_have_text("削除しました")
    expect(dialog_message(page)).to_have_text(
        "「配当の持続性」を削除しました。")
    dialog_ok(page).click()

    # リストから消え、選択は「選択してください」に戻り無効化。
    # スクリーニング内容欄の入力は残る（保存し直せる）。
    expect(page.locator("#screening-template option")).to_have_count(1)
    expect(page.locator("#screening-template")).to_have_value("")
    expect(delete_btn).to_be_disabled()
    expect(page.locator("#screening-request")).to_have_value(
        "配当の持続性を評価してください")

    # 再読み込みしても出てこない
    page.reload()
    expect(page.locator(
        "#screening-template option", has_text="配当の持続性")
    ).to_have_count(0)
    expect(page.locator("#screening-template-delete")).to_be_disabled()
