"""Issue #822: 費用画面「生活費」の操作スモーク。

実ブラウザで、空の状態→「＋」追加（円／月初期・名前欄選択状態）
→付け替え・金額変更で年額換算／小計／合計が追随→単位変更→
再読み込み後も保持→削除で空の状態に戻る、までを通す。
税・社会保険は現行のまま（生活費の下）であることも見る。
"""
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_message, dialog_ok


def test_living_expenses_add_edit_delete(page, app_server):
    page.goto(app_server + "/expenses")

    # 生活費が税・社会保険の上、初回は空の状態
    headings = page.locator(".expense-section-head h2")
    expect(headings).to_have_text(
        ["生活費", "住居費・個別費用", "税・社会保険"])
    living = page.locator(".expense-section").nth(0)
    expect(living.get_by_text("項目はまだありません。")).to_have_count(1)
    expect(page.locator(
        "[data-subtotal-for='living_expenses']")).to_have_text("0円")
    expect(page.locator("#expense-total")).to_have_text("0円")

    # 「＋」で追加：名前欄を選択状態で開き、単位は円／月
    page.get_by_label("生活費の項目を追加する").click()
    name = page.locator(
        "tr[data-item-id] input.expense-name[value='新しい項目']")
    expect(name).to_be_focused()
    selected = name.evaluate(
        "el => [el.selectionStart, el.selectionEnd, el.value.length]")
    assert selected[0] == 0 and selected[1] == selected[2]
    expect(page.get_by_label("新しい項目の単位")).to_have_value("monthly")
    expect(page.get_by_label("新しい項目の金額（円／月）")).to_have_value("0")

    # 付け替えると読み上げ名が追随する（再読み込みなし）
    name.fill("項目A")
    name.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    expect(page.get_by_label("項目Aを削除する")).to_have_count(1)
    expect(page.get_by_label("項目Aの金額（円／月）")).to_have_count(1)
    expect(page.get_by_label("項目Aの単位")).to_have_count(1)

    # 金額を入れると年額換算・小計・合計がその場で追随する
    amount = page.get_by_label("項目Aの金額（円／月）")
    amount.fill("10000")
    amount.blur()
    row = page.locator(".expense-section").nth(0).locator(
        "tr[data-item-id]")
    expect(row.locator("[data-annual-for]")).to_have_text("120,000円")
    expect(page.locator(
        "[data-subtotal-for='living_expenses']")).to_have_text("120,000円")
    expect(page.locator("#expense-total")).to_have_text("120,000円")

    # 単位を円／年に変えると換算と金額の読み上げ名が追随する
    page.get_by_label("項目Aの単位").select_option("annual")
    expect(row.locator("[data-annual-for]")).to_have_text("10,000円")
    expect(page.locator(
        "[data-subtotal-for='living_expenses']")).to_have_text("10,000円")
    expect(page.locator("#expense-total")).to_have_text("10,000円")
    expect(page.get_by_label("項目Aの金額（円／年）")).to_have_count(1)

    # 再読み込み後も保持される
    page.reload()
    expect(page.get_by_label("項目Aの金額（円／年）")).to_have_value("10000")
    expect(page.get_by_label("項目Aの単位")).to_have_value("annual")
    expect(page.locator("#expense-total")).to_have_text("10,000円")

    # 削除すると空の状態に戻る（確認の項目名は付け替え後の名前）
    page.get_by_label("項目Aを削除する").click()
    expect(dialog_message(page)).to_have_text("項目A を削除します。")
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.get_by_label("項目Aを削除する")).to_have_count(0)
    living = page.locator(".expense-section").nth(0)
    expect(living.get_by_text("項目はまだありません。")).to_have_count(1)
    expect(page.locator(
        "[data-subtotal-for='living_expenses']")).to_have_text("0円")
    expect(page.locator("#expense-total")).to_have_text("0円")
    # 税・社会保険の初期項目はそのまま残る
    expect(page.get_by_label("年金保険料の金額（円／月）")).to_have_count(1)
