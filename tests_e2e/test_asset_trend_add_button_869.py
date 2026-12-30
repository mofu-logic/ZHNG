"""Issue #869: 資産推移グラフの追加ボタンの最大到達時の表示。

組み合わせが最大5つになった直後（再読み込みなし）に、追加
ボタンが「＋ 組み合わせを追加（最大5つ）」の無効表示になる
ことを実ブラウザで確認する。あわせて、1つ削除して最大未満に
戻ると通常のラベル・有効状態に戻ることも通す。
"""
from playwright.sync_api import expect

from helpers import dialog_ok, dialog_title


def test_add_button_disabled_at_max_combinations(page, app_server):
    page.goto(app_server + "/asset-trend-graph")
    switch = page.locator("#combo-switch")
    expect(switch.locator("option")).to_have_count(2)

    add = page.locator("#add-combo")
    expect(add).to_have_text("＋ 組み合わせを追加")
    expect(add).to_be_enabled()

    # 組み合わせを最大5つまで増やす。
    for count in (3, 4, 5):
        add.click()
        expect(switch.locator("option")).to_have_count(count)

    # 最大到達直後、再読み込みなしで無効表示になること。
    expect(add).to_have_text("＋ 組み合わせを追加（最大5つ）")
    expect(add).to_be_disabled()

    # 1つ削除して最大未満に戻ると、通常の表示に戻ること。
    page.get_by_role(
        "button", name="この組み合わせを削除").click()
    expect(dialog_title(page)).to_have_text(
        "組み合わせを削除しますか？")
    dialog_ok(page).click()
    expect(dialog_title(page)).to_have_text("削除しました")
    dialog_ok(page).click()
    expect(switch.locator("option")).to_have_count(4)
    expect(add).to_have_text("＋ 組み合わせを追加")
    expect(add).to_be_enabled()
