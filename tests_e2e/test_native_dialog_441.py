"""S5 本体（#441）: ネイティブ <dialog> の実ブラウザ確認。

共通基盤 showDialog が <dialog> + showModal() で開き、Esc・背面
クリックで取消になり、閉じた後にフォーカスが戻ること。フォーム用
ダイアログの上に重ねたとき Esc が最前面だけを閉じること。
"""
from playwright.sync_api import expect


def _open_confirm(page, app_server):
    page.goto(app_server + "/")
    page.evaluate(
        """() => {
          window._dlgResult = 'pending';
          showDialog({title: '確認', message: '本文です。',
                      okText: 'OK', cancelText: 'キャンセル'})
            .then(v => { window._dlgResult = v; });
        }"""
    )
    dlg = page.locator("body > dialog.dlg")
    expect(dlg).to_be_visible()
    return dlg


def test_show_dialog_is_native_modal(page, app_server):
    dlg = _open_confirm(page, app_server)
    assert dlg.evaluate("el => el.open && el.matches(':modal')")
    assert dlg.get_attribute("closedby") == "any"
    # 背景は inert: 背後のボタンへフォーカスを移せない。
    focused = page.evaluate(
        """() => {
          document.getElementById('holding-add-open').focus();
          return document.activeElement.id;
        }"""
    )
    assert focused != "holding-add-open"
    dlg.locator(".dlg-btns button:not(.dlg-cancel)").click()
    page.wait_for_function("window._dlgResult === true")


def test_show_dialog_esc_is_cancel_and_focus_returns(page, app_server):
    page.goto(app_server + "/")
    page.locator("#holding-add-open").focus()
    page.evaluate(
        """() => {
          window._dlgResult = 'pending';
          showDialog({title: '確認', message: '本文です。',
                      okText: 'OK', cancelText: 'キャンセル'})
            .then(v => { window._dlgResult = v; });
        }"""
    )
    expect(page.locator("body > dialog.dlg")).to_be_visible()
    page.keyboard.press("Escape")
    page.wait_for_function("window._dlgResult === false")
    assert page.evaluate("document.activeElement.id") == "holding-add-open"


def test_show_dialog_backdrop_click_is_cancel(page, app_server):
    _open_confirm(page, app_server)
    page.mouse.click(20, 20)
    page.wait_for_function("window._dlgResult === false")


def test_esc_closes_only_topmost(page, app_server):
    page.goto(app_server + "/")
    page.locator("#holding-add-open").click()
    form = page.locator(".dlg:visible").first
    expect(form).to_be_visible()
    page.evaluate(
        """() => {
          window._dlgResult = 'pending';
          showDialog({title: 'エラー', message: '本文です。'})
            .then(v => { window._dlgResult = v; });
        }"""
    )
    expect(page.locator("body > dialog.dlg")).to_be_visible()
    page.keyboard.press("Escape")
    page.wait_for_function("window._dlgResult === false")
    # 下のフォーム用ダイアログは開いたまま。
    expect(form).to_be_visible()
    page.keyboard.press("Escape")
    expect(form).to_be_hidden()
