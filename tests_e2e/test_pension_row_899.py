"""Issue #899: 年金資産（案B）の操作スモーク。

実ブラウザで、資産と収入画面の全分類の表に横スクロールバーが
出ないこと（はみ出し0px）、入力欄幅が案B（項目名170px・金額
110px・掛け金90px）で全分類そろうこと、公的年金の補助文が
行を作らず「？」ポップアップに出ること（#901）、「？」が
単位「円／月」の右隣にあり、カードがその左端に合うこと（#903）、
費用と税金画面でも共有クラスの幅が同じではみ出しが無いことを
確認する。あわせて公的年金の月額を直すと年額換算が追随して
即時保存されることも通す。
"""
from playwright.sync_api import expect

OVERFLOW_JS = """
() => [...document.querySelectorAll('.category-item-table')].map(
  (w) => w.scrollWidth - w.clientWidth)
"""

WIDTHS_JS = """
(sel) => [...document.querySelectorAll(sel)].map(
  (el) => Math.round(el.getBoundingClientRect().width))
"""


def test_pension_row_plan_b_no_overflow(page, app_server):
    page.goto(app_server + "/assets")
    # 全分類の表ではみ出し0px（横スクロールバーが出ない）
    assert page.evaluate(OVERFLOW_JS) == [0, 0, 0]
    # 入力欄幅は全分類で同じ（案B）
    assert set(page.evaluate(WIDTHS_JS, ".asset-name")) == {170}
    assert set(page.evaluate(WIDTHS_JS, ".asset-amount")) == {110}
    assert set(page.evaluate(WIDTHS_JS, ".contrib-amount")) == {90}

    row = page.locator("tr[data-kind='public_pension']")
    expect(row.locator(".asset-unit")).to_have_text("円／月")
    # 入力行は4セルで列をまたがない（列幅を崩さない、#901）
    expect(row.locator("td")).to_have_count(4)
    expect(row.locator("td[colspan]")).to_have_count(0)
    amount = page.get_by_label(
        "公的年金の65歳時点の受給見込額（円／月）")
    amount.fill("150000")
    # 補助文の行は無く、「？」の data-tip が入力に追随する
    expect(page.locator("tr.pension-note-row")).to_have_count(0)
    help_tip = row.locator(".item-amount-cell .help")
    expect(help_tip).to_have_text("?")
    expect(help_tip).to_have_attribute(
        "data-tip",
        "65歳時点の受給見込額：年額換算 "
        "1,800,000円／年（小計に含めません）")
    # 「？」は単位「円／月」の右隣（セルの右端へ寄らない、#903）
    unit_box = row.locator(".asset-unit").bounding_box()
    help_box = help_tip.bounding_box()
    assert unit_box is not None and help_box is not None
    gap = help_box["x"] - (unit_box["x"] + unit_box["width"])
    assert abs(gap - 8) <= 1, gap
    # ホバーで共有popoverに同じ文言が出る
    help_tip.hover()
    # カードは「？」の左端に合わせて右側へ出る（#903）
    popover_box = page.locator("#tooltip-popover").bounding_box()
    assert popover_box is not None
    assert abs(popover_box["x"] - help_box["x"]) <= 1, popover_box
    assert popover_box["x"] + popover_box["width"] <= 1280
    expect(page.locator("#tooltip-popover")).to_have_text(
        "65歳時点の受給見込額：年額換算 "
        "1,800,000円／年（小計に含めません）")
    page.mouse.move(0, 0)
    amount.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    # 保存後もはみ出しが無い
    assert page.evaluate(OVERFLOW_JS) == [0, 0, 0]

    # 費用と税金画面（入力欄クラスを共有）も同じ幅ではみ出し無し
    page.goto(app_server + "/expenses")
    overflows = page.evaluate(OVERFLOW_JS)
    assert overflows and all(v == 0 for v in overflows), overflows
    assert set(page.evaluate(WIDTHS_JS, ".expense-name")) == {170}
    assert set(page.evaluate(WIDTHS_JS, ".expense-amount")) == {110}
