"""Issue #865: 公的年金の円／月表示の操作スモーク。

実ブラウザで、公的年金の入力行が列をまたがない形で出ること、
補助文が「？」ポップアップに出ること（#901）、月額を直すと
年額換算がその場で変わり、即時保存されて再読み込みしても
残ることを確認する。
"""
from playwright.sync_api import expect


def test_public_pension_monthly_edit_updates_annual(page, app_server):
    page.goto(app_server + "/assets")
    amount = page.get_by_label(
        "公的年金の65歳時点の受給見込額（円／月）")
    row = page.locator("tr[data-kind='public_pension']")
    # 項目名／金額／掛け金／操作の4セルで、列をまたがない
    expect(row.locator("td")).to_have_count(4)
    expect(row.locator("td[colspan]")).to_have_count(0)
    help_tip = row.locator(".item-amount-cell .help")
    expect(help_tip).to_have_attribute(
        "data-tip",
        "65歳時点の受給見込額：年額換算 "
        "0円／年（小計に含めません）")

    amount.fill("150000")
    # 入力の時点で年額換算が追随する
    expect(help_tip).to_have_attribute(
        "data-tip",
        "65歳時点の受給見込額：年額換算 "
        "1,800,000円／年（小計に含めません）")
    amount.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")

    page.reload()
    expect(page.get_by_label(
        "公的年金の65歳時点の受給見込額（円／月）")
    ).to_have_value("150000")
    row = page.locator("tr[data-kind='public_pension']")
    help_tip = row.locator(".item-amount-cell .help")
    expect(help_tip).to_have_attribute(
        "data-tip",
        "65歳時点の受給見込額：年額換算 "
        "1,800,000円／年（小計に含めません）")
    # 「？」は金額セルの中に収まる
    conv_box = help_tip.bounding_box()
    cell_box = row.locator("td").nth(1).bounding_box()
    assert conv_box["x"] >= cell_box["x"]
    assert (conv_box["x"] + conv_box["width"]
            <= cell_box["x"] + cell_box["width"] + 1)
