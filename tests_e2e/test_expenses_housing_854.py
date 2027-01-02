"""Issue #854: 費用画面「住居費・個別費用」の操作スモーク。

実ブラウザで、空の状態→「＋」追加直後の空の行→再読み込み後も
残る→タイプ選択で内容の入力欄が出る→小計・合計が追随→
タイプ切替で入力値が残る→一度だけの別合計と未完成行の除外→
削除、までを通す。
"""
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_message, dialog_ok


def _housing_section(page):
    return page.locator(".expense-section").nth(1)


def test_housing_expenses_add_edit_delete(page, app_server):
    page.goto(app_server + "/expenses")

    headings = page.locator(".expense-section-head h2")
    expect(headings).to_have_text(
        ["生活費", "住居費・個別費用", "税・社会保険"])
    expect(page.get_by_text("費用合計", exact=True)).to_have_count(1)
    expect(page.get_by_text(
        "1年目の生活費、住居費・個別費用、税・社会保険の合計です。"
    )).to_have_count(1)
    expect(page.get_by_text(
        "一度だけ、初年度以外の費用は含みません。")).to_have_count(1)
    housing = _housing_section(page)
    expect(housing.get_by_text("項目はまだありません。")).to_have_count(1)
    expect(page.locator(
        "[data-subtotal-for='housing_individual']")).to_have_text("0円")
    expect(page.locator("#expense-total")).to_have_text("0円")

    # 「＋」追加直後は項目名・タイプ・内容とも空で、開始時の
    # 年額は「―」
    page.get_by_label("住居費・個別費用の項目を追加する").click()
    row = housing.locator("tr.housing-row[data-item-id]")
    expect(row).to_have_count(1)
    name = row.locator("[data-field='name']")
    expect(name).to_be_focused()
    expect(name).to_have_value("")
    expect(row.locator("[data-field='item_type']")).to_have_value("")
    expect(row.locator("[data-detail-cell] input")).to_have_count(0)
    expect(row.locator("[data-annual-for]")).to_have_text("―")

    # 入力途中の空の行は再読み込み後も残る
    page.reload()
    housing = _housing_section(page)
    row = housing.locator("tr.housing-row[data-item-id]")
    expect(row).to_have_count(1)
    expect(row.locator("[data-field='name']")).to_have_value("")
    expect(row.locator("[data-field='item_type']")).to_have_value("")

    # 名前を付け、タイプを選ぶと内容の入力欄が空で出る
    name = row.locator("[data-field='name']")
    name.fill("家賃")
    name.blur()
    expect(page.get_by_label("家賃のタイプ")).to_have_count(1)
    page.get_by_label("家賃のタイプ").select_option("until")
    expect(page.get_by_label("家賃の年数")).to_have_value("")
    expect(page.get_by_label("家賃の払い方")).to_have_value("")
    expect(page.get_by_label("家賃の金額")).to_have_value("")
    expect(row.locator("[data-annual-for]")).to_have_text("―")

    # 5年目まで毎月80,000円 → 開始時の年額960,000円が
    # 小計・費用合計に乗る
    years = page.get_by_label("家賃の年数")
    years.fill("5")
    years.blur()
    page.get_by_label("家賃の払い方").select_option("monthly")
    amount = page.get_by_label("家賃の金額")
    amount.fill("80000")
    amount.blur()
    expect(row.locator("[data-annual-for]")).to_have_text("960,000円")
    expect(page.locator(
        "[data-subtotal-for='housing_individual']")
    ).to_have_text("960,000円")
    expect(page.locator("#expense-total")).to_have_text("960,000円")

    # タイプを将来開始へ切り替えても入力値は残り、5年目以降は
    # 初年度にかからないため「―」で小計から外れる。戻すと復活する
    page.get_by_label("家賃のタイプ").select_option("from")
    expect(page.get_by_label("家賃の年数")).to_have_value("5")
    expect(page.get_by_label("家賃の払い方")).to_have_value("monthly")
    expect(page.get_by_label("家賃の金額")).to_have_value("80000")
    expect(row.locator("[data-annual-for]")).to_have_text("―")
    expect(page.locator("#expense-total")).to_have_text("0円")
    page.get_by_label("家賃のタイプ").select_option("until")
    expect(row.locator("[data-annual-for]")).to_have_text("960,000円")

    # 定期的・10年に一度は小計に乗らず、1年に一度にすると乗る
    page.get_by_label("住居費・個別費用の項目を追加する").click()
    row2 = housing.locator("tr.housing-row[data-item-id]").nth(1)
    name2 = row2.locator("[data-field='name']")
    name2.fill("買い替え")
    name2.blur()
    expect(page.get_by_label("買い替えのタイプ")).to_have_count(1)
    page.get_by_label("買い替えのタイプ").select_option("periodic")
    # 定期的には毎月／毎年の選択を出さない
    expect(row2.locator("[data-field='period']")).to_have_count(0)
    years2 = page.get_by_label("買い替えの年数")
    years2.fill("10")
    years2.blur()
    amount2 = page.get_by_label("買い替えの金額")
    amount2.fill("200000")
    amount2.blur()
    expect(row2.locator("[data-annual-for]")).to_have_text("―")
    expect(page.locator("#expense-total")).to_have_text("960,000円")
    years2.fill("1")
    years2.blur()
    expect(row2.locator("[data-annual-for]")).to_have_text("200,000円")
    expect(page.locator("#expense-total")).to_have_text("1,160,000円")

    # 一度だけへ切り替えると小計から外れ、別合計に出る
    page.get_by_label("買い替えのタイプ").select_option("once")
    expect(page.get_by_label("買い替えの金額")).to_have_value("200000")
    expect(row2.locator("[data-annual-for]")).to_have_text("―")
    expect(page.locator("#expense-total")).to_have_text("960,000円")
    expect(page.locator(
        "[data-once-total-for='housing_individual']")
    ).to_have_text("一度だけの費用 合計 200,000円（小計に含めません）")

    # 年数が空の未完成な一度だけは別合計に含めず、再読み込み後も残る
    page.get_by_label("住居費・個別費用の項目を追加する").click()
    row3 = housing.locator("tr.housing-row[data-item-id]").nth(2)
    name3 = row3.locator("[data-field='name']")
    name3.fill("購入予定")
    name3.blur()
    expect(page.get_by_label("購入予定のタイプ")).to_have_count(1)
    page.get_by_label("購入予定のタイプ").select_option("once")
    amount3 = page.get_by_label("購入予定の金額")
    amount3.fill("1000000")
    with page.expect_response(
            lambda r: "/api/v1/expense-items/" in r.url
            and r.request.method == "PUT"):
        amount3.blur()
    expect(row3.locator("[data-annual-for]")).to_have_text("―")
    expect(page.locator(
        "[data-once-total-for='housing_individual']")
    ).to_have_text("一度だけの費用 合計 200,000円（小計に含めません）")
    page.reload()
    housing = _housing_section(page)
    expect(housing.locator("tr.housing-row[data-item-id]")).to_have_count(3)
    expect(page.get_by_label("購入予定の金額")).to_have_value("1000000")
    expect(page.get_by_label("購入予定の年数")).to_have_value("")
    expect(page.locator("#expense-total")).to_have_text("960,000円")

    # 削除するとその場で行が消え、合計・別合計が追随する
    page.get_by_label("購入予定を削除する").click()
    expect(dialog_message(page)).to_have_text("購入予定 を削除します。")
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.get_by_label("購入予定を削除する")).to_have_count(0)
    page.get_by_label("家賃を削除する").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.get_by_label("家賃を削除する")).to_have_count(0)
    expect(page.locator(
        "[data-subtotal-for='housing_individual']")).to_have_text("0円")
    expect(page.locator("#expense-total")).to_have_text("0円")
    # 税・社会保険の初期項目はそのまま残る
    expect(page.get_by_label("年金保険料の金額（円／月）")).to_have_count(1)
