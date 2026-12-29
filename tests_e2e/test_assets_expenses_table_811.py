"""Issue #811: 資産・費用画面の表形式（案C）の操作スモーク。

実ブラウザで、見出し行だけ紺の表が出ること、金額の即時保存で
小計・年額換算がその場で更新されること、「＋」追加と削除が
表の最終行・操作列から通ることを確認する。
"""
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_ok


def test_assets_table_edit_add_delete(page, app_server):
    page.goto(app_server + "/assets")
    # 分類ごとに表があり、見出し行の列名が出る（掛け金は年金資産だけ）
    tables = page.locator("table")
    expect(tables).to_have_count(3)
    expect(tables.nth(2).locator("thead th")).to_have_text(
        ["項目名", "金額", "掛け金", "操作"])
    # 入力欄は見出しセルに入っていない
    expect(page.locator("th input")).to_have_count(0)

    # 金額を直すと即時保存され、再読み込みしても残る
    amount = page.get_by_label("銀行預金の金額（円）")
    amount.fill("123456")
    amount.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    page.reload()
    expect(page.get_by_label("銀行預金の金額（円）")).to_have_value(
        "123456")

    # 「＋」（表の最終行）で現金資産に項目を追加し、名前を付け替える
    page.get_by_label("現金資産の項目を追加する").click()
    name = page.locator(
        "tr[data-item-id] input.asset-name[value='新しい項目']")
    expect(name).to_be_focused()
    name.fill("定期預金")
    name.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    page.reload()

    # 操作列の削除ボタンから確認→結果ダイアログまで通る
    page.get_by_label("定期預金を削除する").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.get_by_label("定期預金を削除する")).to_have_count(0)


def test_expenses_table_edit_add_delete(page, app_server):
    page.goto(app_server + "/expenses")
    # 分類ごとに表がある（生活費・住居費・個別費用・税・社会保険）
    table = page.locator("table")
    expect(table).to_have_count(3)
    expect(table.nth(0).locator("thead th")).to_have_text(
        ["項目名", "金額", "年額換算", "操作"])
    expect(table.nth(1).locator("thead th")).to_have_text(
        ["項目名", "タイプ", "内容", "開始時の年額", "操作"])
    expect(table.nth(2).locator("thead th")).to_have_text(
        ["項目名", "金額", "年額換算", "操作"])
    expect(page.locator("th input")).to_have_count(0)

    # 月額を直すと年額換算（列名と重複する文言なし）がその場で変わる
    amount = page.get_by_label("年金保険料の金額（円／月）")
    amount.fill("10000")
    amount.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    row = page.locator("tr[data-item-id]", has=amount)
    expect(row.locator("[data-annual-for]")).to_have_text("120,000円")

    # 「＋」で追加し、操作列から削除する
    page.get_by_label("税・社会保険の項目を追加する").click()
    name = page.locator(
        "tr[data-item-id] input.expense-name[value='新しい項目']")
    expect(name).to_be_focused()
    name.fill("固定資産税")
    name.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    page.reload()
    page.get_by_label("固定資産税を削除する").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.get_by_label("固定資産税を削除する")).to_have_count(0)
