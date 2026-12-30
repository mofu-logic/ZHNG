"""Issue #899: 年金資産（案B）の操作スモーク。

実ブラウザで、資産と収入画面の全分類の表に横スクロールバーが
出ないこと（はみ出し0px）、入力欄幅が案B（項目名170px・金額
110px・掛け金90px）で全分類そろうこと、公的年金の文言が1行に
整理されていること、費用と税金画面でも共有クラスの幅が同じで
はみ出しが無いことを確認する。あわせて公的年金の月額を直すと
年額換算が追随して即時保存されることも通す。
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
    amount = page.get_by_label(
        "公的年金の65歳時点の受給見込額（円／月）")
    amount.fill("150000")
    expect(row.locator("[data-pension-annual]")).to_have_text(
        "65歳時点の受給見込額：年額換算 "
        "1,800,000円／年（180万円／年）（小計に含めません）")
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
