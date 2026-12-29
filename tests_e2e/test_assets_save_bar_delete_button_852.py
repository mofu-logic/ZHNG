"""Issue #852: 資産画面の保存バーの削除ボタンの操作スモークテスト。

「削除」がページの副アクション（危険）の型（副アクション寸法・
赤枠・赤文字）で描画され、「上書き保存」と高さがそろうことと、
名前をつけて保存→削除の操作が完了まで通ることを実ブラウザで
確認する。
"""
from playwright.sync_api import expect

from tests_e2e.helpers import dialog_ok, dialog_title


def _metrics(locator):
    return locator.evaluate(
        """el => {
          const r = el.getBoundingClientRect();
          const s = getComputedStyle(el);
          return {
            height: r.height,
            fontSize: s.fontSize,
            color: s.color,
            borderColor: s.borderTopColor,
            backgroundColor: s.backgroundColor,
            borderRadius: s.borderTopLeftRadius,
          };
        }"""
    )


def test_save_bar_delete_button_matches_overwrite_height(page, app_server):
    page.goto(app_server + "/assets")
    overwrite = page.locator("#saved-asset-overwrite")
    delete = page.locator("#saved-asset-delete")
    expect(delete).to_be_disabled()

    # 名前をつけて保存し、削除が有効な状態で描画を測る
    page.get_by_role("button", name="名前をつけて保存").click()
    page.locator("#saved-asset-save-as-name").fill("削除ボタンの見本")
    page.get_by_role("button", name="この名前で保存").click()
    expect(page.locator("#saved-asset-save-as-dialog")).to_be_hidden()
    expect(delete).to_be_enabled()
    expect(overwrite).to_be_enabled()

    over = _metrics(overwrite)
    dele = _metrics(delete)
    # 高さと文字・角丸は副アクションとそろう
    assert dele["height"] == over["height"], (dele, over)
    assert dele["fontSize"] == over["fontSize"] == "14.5px"
    assert dele["borderRadius"] == over["borderRadius"] == "8px"
    # 白背景・赤文字・赤枠（danger #c62f3b）
    assert dele["backgroundColor"] == "rgb(255, 255, 255)"
    assert dele["color"] == "rgb(198, 47, 59)"
    assert dele["borderColor"] == "rgb(198, 47, 59)"

    # 削除の操作が確認→結果まで通る
    delete.click()
    expect(dialog_title(page)).to_have_text("保存した資産を削除しますか？")
    dialog_ok(page).click()
    expect(dialog_title(page)).to_have_text("削除しました")
    dialog_ok(page).click()
    select = page.locator("#saved-asset-select")
    expect(select.locator("option")).to_have_count(1)
    expect(delete).to_be_disabled()
