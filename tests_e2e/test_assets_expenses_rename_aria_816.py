"""Issue #816: 項目名を付け替えた直後の読み上げ名の追随。

資産・費用画面で項目名を付け替え、即時保存が完了した時点で、
再読み込みなしに削除ボタン・金額・掛け金・単位の読み上げ名と
削除確認の項目名が新しい項目名になることを確認する。
"""
from playwright.sync_api import expect

from helpers import dialog_cancel, dialog_message


def test_assets_rename_updates_labels_without_reload(page, app_server):
    page.goto(app_server + "/assets")

    # 年金資産に項目を追加し、名前を付け替える（掛け金も持つ行）
    page.get_by_label("年金資産の項目を追加する").click()
    name = page.locator(
        "tr[data-item-id] input.asset-name[value='新しい項目']")
    expect(name).to_be_focused()
    name.fill("個人年金")
    name.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")

    # 再読み込みなしで読み上げ名が新しい項目名になる
    expect(page.get_by_label("個人年金を削除する")).to_have_count(1)
    expect(page.get_by_label("個人年金の金額（円）")).to_have_count(1)
    expect(page.get_by_label("個人年金の掛け金（円／月）")).to_have_count(1)
    expect(page.get_by_label("新しい項目を削除する")).to_have_count(0)

    # 削除確認の項目名も新しい名前になる
    page.get_by_label("個人年金を削除する").click()
    expect(dialog_message(page)).to_have_text("個人年金 を削除します。")
    dialog_cancel(page).click()


def test_expenses_rename_and_period_update_labels(page, app_server):
    page.goto(app_server + "/expenses")

    # 項目を追加し、名前を付け替える
    page.get_by_label("税・社会保険の項目を追加する").click()
    name = page.locator(
        "tr[data-item-id] input.expense-name[value='新しい項目']")
    expect(name).to_be_focused()
    name.fill("固定資産税")
    name.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")

    # 再読み込みなしで読み上げ名が新しい項目名になる
    expect(page.get_by_label("固定資産税を削除する")).to_have_count(1)
    expect(page.get_by_label("固定資産税の金額（円／年）")).to_have_count(1)
    expect(page.get_by_label("新しい項目を削除する")).to_have_count(0)

    # 単位を変えると金額の読み上げ名の単位も追随する
    page.get_by_label("固定資産税の単位").select_option("monthly")
    expect(page.locator(".toast")).to_have_text("保存しました")
    expect(page.get_by_label("固定資産税の金額（円／月）")).to_have_count(1)

    # 削除確認の項目名も新しい名前になる
    page.get_by_label("固定資産税を削除する").click()
    expect(dialog_message(page)).to_have_text("固定資産税 を削除します。")
    dialog_cancel(page).click()
