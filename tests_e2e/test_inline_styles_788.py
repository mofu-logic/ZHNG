"""Issue #788 判断1: インラインスタイル寄せ後の見え方・操作スモーク。

クラスへ寄せても、初期非表示の出し入れ（注文タブ）と
寄せた型の見え方（行操作セルの右寄せ、選択肢ラベル）が
従来どおりであることを確かめる。
"""
from playwright.sync_api import expect


def test_orders_tab_panels_toggle(page, app_server):
    page.goto(app_server + "/orders-and-stock-events")
    expect(page.locator("#panel-buy")).to_be_visible()
    expect(page.locator("#panel-sell")).to_be_hidden()
    page.locator("[data-tab='sell']").click()
    expect(page.locator("#panel-sell")).to_be_visible()
    expect(page.locator("#panel-buy")).to_be_hidden()
    page.locator("[data-tab='buy']").click()
    expect(page.locator("#panel-buy")).to_be_visible()


def test_catalog_aligned_classes_render(page, app_server):
    page.goto(app_server + "/component-catalog")
    row_actions = page.locator("td.row-actions").first
    expect(row_actions).to_be_visible()
    assert row_actions.evaluate(
        "el => getComputedStyle(el).justifyContent") in ("flex-end", "flow-end")
    choice = page.locator("label.choice-label").first
    assert choice.evaluate(
        "el => getComputedStyle(el).display") in ("inline-flex", "flex")
    raw = page.locator("pre.raw-text").first
    assert raw.evaluate(
        "el => getComputedStyle(el).whiteSpace") == "pre-wrap"
