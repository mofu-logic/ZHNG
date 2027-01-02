"""Issue #856: 費用画面の分類ごとの名前付き保存の操作スモーク。

分類ごとの保存バーの切り替え、下書き編集と上書き保存、未保存の
表示と破棄確認、保存名の重複（分類の中だけ不可）、削除と、
未完成行の背景色・保存可否の切り替わりを実ブラウザで通す。
"""
from playwright.sync_api import expect

from helpers import dialog_cancel, dialog_ok, dialog_title


def _section(page, category):
    return page.locator(
        f".expense-section[data-category='{category}']")


def _save_as(page, section, name):
    section.locator("[data-save-as]").click()
    dialog = page.locator("#saved-expense-save-as-dialog")
    expect(dialog).to_be_visible()
    page.locator("#saved-expense-save-as-name").fill(name)
    page.get_by_role("button", name="この名前で保存").click()
    expect(dialog).to_be_hidden()


def test_saved_expense_state_flow(page, app_server):
    page.goto(app_server + "/expenses")
    living = _section(page, "living_expenses")
    tax = _section(page, "tax_social_insurance")
    living_select = living.locator("[data-save-select]")
    expect(living_select.locator("option")).to_have_count(1)
    expect(living_select.locator("option:checked")).to_have_text(
        "現在の生活費")
    expect(living.locator("[data-overwrite]")).to_be_disabled()
    expect(living.locator("[data-delete-state]")).to_be_disabled()
    expect(living.locator("[data-dirty]")).to_be_hidden()

    # 現在の生活費へ項目を入れて即時保存し、名前をつけて保存する
    living.get_by_label("生活費の項目を追加する").click()
    name = living.locator("tr.expense-row [data-field='name']")
    name.fill("食費")
    name.blur()
    amount = living.get_by_label("食費の金額（円／月）")
    amount.fill("60000")
    amount.blur()
    expect(page.locator("#expense-total")).to_have_text("720,000円")
    _save_as(page, living, "通常")
    expect(living_select.locator("option:checked")).to_have_text("通常")
    expect(living.locator("[data-overwrite]")).to_be_enabled()
    expect(living.locator("[data-delete-state]")).to_be_enabled()
    expect(living.locator("[data-dirty]")).to_be_hidden()

    # 同じ分類で同じ名前では保存できず、理由がダイアログに残る
    living.locator("[data-save-as]").click()
    page.locator("#saved-expense-save-as-name").fill("通常")
    page.get_by_role("button", name="この名前で保存").click()
    expect(page.locator(
        "#saved-expense-save-as-error")).to_contain_text(
            "同じ名前では保存できません")
    page.locator("#saved-expense-save-as-cancel").click()

    # 別の分類には同じ名前を付けられる（分類ごとに独立）
    _save_as(page, tax, "通常")
    expect(tax.locator("[data-save-select] option:checked")
           ).to_have_text("通常")

    # 下書きで金額を変えると未保存になり、合計は表示中の
    # 組み合わせで計算する。税・社会保険の切り替えでは
    # 生活費の破棄確認は出ない
    amount = living.get_by_label("食費の金額（円／月）")
    amount.fill("45000")
    amount.blur()
    expect(living.locator("[data-dirty]")).to_be_visible()
    expect(living.locator("[data-dirty]")).to_have_text(
        "未保存の変更があります")
    expect(page.locator("#expense-total")).to_have_text("540,000円")
    tax.locator("[data-save-select]").select_option(
        label="現在の税・社会保険")
    expect(living.locator("[data-dirty]")).to_be_visible()
    expect(living.get_by_label(
        "食費の金額（円／月）")).to_have_value("45000")

    # 未保存のまま切り替えようとすると、その分類だけ破棄確認が出る
    living_select.select_option(label="現在の生活費")
    expect(dialog_title(page)).to_have_text(
        "未保存の変更を破棄しますか？")
    dialog_cancel(page).click()
    expect(living_select.locator("option:checked")).to_have_text("通常")
    expect(living.get_by_label(
        "食費の金額（円／月）")).to_have_value("45000")

    # 上書き保存で確定し、現在の生活費は変わらない
    living.locator("[data-overwrite]").click()
    expect(living.locator("[data-dirty]")).to_be_hidden()
    living_select.select_option(label="現在の生活費")
    expect(living.get_by_label(
        "食費の金額（円／月）")).to_have_value("60000")
    expect(page.locator("#expense-total")).to_have_text("720,000円")
    living_select.select_option(label="通常")
    expect(living.get_by_label(
        "食費の金額（円／月）")).to_have_value("45000")
    expect(page.locator("#expense-total")).to_have_text("540,000円")
    # 合計カードの表記は現行のまま
    expect(page.get_by_text("費用合計", exact=True)).to_have_count(1)

    # 下書きの行削除は確認なしで、破棄すれば戻る
    living.get_by_label("食費を削除する").click()
    expect(living.locator("tr.expense-row[data-item-id]")
           ).to_have_count(0)
    expect(living.locator("[data-dirty]")).to_be_visible()
    living_select.select_option(label="現在の生活費")
    expect(dialog_title(page)).to_have_text(
        "未保存の変更を破棄しますか？")
    dialog_ok(page).click()
    expect(living.get_by_label(
        "食費の金額（円／月）")).to_have_value("60000")
    living_select.select_option(label="通常")
    expect(living.get_by_label(
        "食費の金額（円／月）")).to_have_value("45000")

    # 削除は確認→結果ダイアログで、その分類は現在の費用へ戻る。
    # 別分類の同名は残る
    living.locator("[data-delete-state]").click()
    expect(dialog_title(page)).to_have_text(
        "保存した生活費を削除しますか？")
    dialog_ok(page).click()
    expect(dialog_title(page)).to_have_text("削除しました")
    dialog_ok(page).click()
    expect(living_select.locator("option")).to_have_count(1)
    expect(living_select.locator("option:checked")).to_have_text(
        "現在の生活費")
    expect(living.get_by_label(
        "食費の金額（円／月）")).to_have_value("60000")
    expect(tax.locator("[data-save-select] option")).to_have_count(2)


def test_incomplete_housing_row_blocks_saving(page, app_server):
    page.goto(app_server + "/expenses")
    housing = _section(page, "housing_individual")
    save_as = housing.locator("[data-save-as]")
    expect(save_as).to_be_enabled()

    # 「＋」で足した空の行は背景色だけが変わり、保存できない。
    # 理由文や印は出ない
    housing.get_by_label("住居費・個別費用の項目を追加する").click()
    row = housing.locator("tr.housing-row[data-item-id]")
    expect(row).to_have_count(1)
    expect(row).to_have_class("housing-row incomplete")
    bg = row.locator("td").first.evaluate(
        "el => getComputedStyle(el).backgroundColor")
    assert bg == "rgb(251, 217, 220)", bg
    expect(save_as).to_be_disabled()
    expect(housing.get_by_text("未完成")).to_have_count(0)

    # 現在の費用に未完成行が残ること自体は現行どおりで、
    # 再読み込み後も色と保存可否が保たれる
    page.reload()
    housing = _section(page, "housing_individual")
    row = housing.locator("tr.housing-row[data-item-id]")
    expect(row).to_have_class("housing-row incomplete")
    expect(housing.locator("[data-save-as]")).to_be_disabled()
    expect(page.locator("#expense-total")).to_have_text("0円")

    # 入力が保存できる値になったら色が戻り、保存できる
    name = row.locator("[data-field='name']")
    name.fill("家賃")
    name.blur()
    expect(row).to_have_class("housing-row incomplete")
    housing.get_by_label("家賃のタイプ").select_option("until")
    years = housing.get_by_label("家賃の年数")
    years.fill("5")
    years.blur()
    housing.get_by_label("家賃の払い方").select_option("monthly")
    expect(row).to_have_class("housing-row incomplete")
    amount = housing.get_by_label("家賃の金額")
    amount.fill("80000")
    amount.blur()
    expect(row).to_have_class("housing-row")
    expect(housing.locator("[data-save-as]")).to_be_enabled()
    expect(page.locator("#expense-total")).to_have_text("960,000円")

    _save_as(page, housing, "賃貸")
    expect(housing.locator("[data-overwrite]")).to_be_enabled()

    # 下書きに未完成行を足すと上書き保存もできなくなり、
    # 行を削除すると戻る
    housing.get_by_label("住居費・個別費用の項目を追加する").click()
    rows = housing.locator("tr.housing-row[data-item-id]")
    expect(rows).to_have_count(2)
    assert rows.nth(1).evaluate(
        "el => el.classList.contains('alt')"
        " && el.classList.contains('incomplete')")
    bg = rows.nth(1).locator("td").first.evaluate(
        "el => getComputedStyle(el).backgroundColor")
    assert bg == "rgb(251, 217, 220)", bg
    expect(housing.locator("[data-save-as]")).to_be_disabled()
    expect(housing.locator("[data-overwrite]")).to_be_disabled()
    expect(housing.locator("[data-dirty]")).to_be_visible()
    rows.nth(1).get_by_label("新しい項目を削除する").click()
    expect(rows).to_have_count(1)
    expect(housing.locator("[data-save-as]")).to_be_enabled()
    expect(housing.locator("[data-overwrite]")).to_be_enabled()
    expect(housing.locator("[data-dirty]")).to_be_hidden()
