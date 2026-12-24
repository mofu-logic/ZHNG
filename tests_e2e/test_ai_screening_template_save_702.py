"""AIスクリーニングの要望テンプレート保存のE2E（Issue #702）。

保存ハンドラが名前入力ダイアログの await 後に e.currentTarget を
読んでいたため、保存リクエストが送られず何も起きなかった。
「配線はあるが動かない」類なので実ブラウザで固定する。
"""

from playwright.sync_api import expect


def _save_template(page, name, method):
    page.click("#screening-template-save")
    dialog = page.locator("body > dialog.dlg[open]").last
    expect(dialog.locator(".dlg-title")).to_have_text(
        "要望テンプレートを保存する")
    dialog.locator("input[type='text']").fill(name)
    with page.expect_response(
            lambda r: "/api/v1/ai-screening-request-templates" in r.url
            and r.request.method == method) as resp_info:
        dialog.locator(".dlg-btns button:not(.dlg-cancel)").click()
    return resp_info.value


def test_screening_template_save_adds_option(page, app_server):
    page.goto(app_server + "/ai-screening")
    page.fill("#screening-request", "配当の持続性を評価してください")
    resp = _save_template(page, "配当の持続性", "POST")
    assert resp.status == 201
    expect(page.locator("#screening-template option")).to_have_count(2)
    expect(page.locator(
        "#screening-template option:checked")).to_have_text("配当の持続性")
    # 同名で保存し直すと上書きされ、選択肢は増えない
    page.fill("#screening-request", "差し替えた要望です")
    resp = _save_template(page, "配当の持続性", "PUT")
    assert resp.status == 200
    expect(page.locator("#screening-template option")).to_have_count(2)
    # 再読み込みしても保存済みテンプレートとして出て、本文が戻る
    page.reload()
    expect(page.locator(
        "#screening-template option", has_text="配当の持続性")
    ).to_have_count(1)
    page.select_option("#screening-template", label="配当の持続性")
    expect(page.locator("#screening-request")).to_have_value(
        "差し替えた要望です")
