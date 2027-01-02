"""Issue #1047: 年間収入の「？」吹き出しが句点ごとに改行されて描画されること。"""
from playwright.sync_api import expect


def test_income_help_popover_breaks_at_each_period(page, app_server):
    page.goto(app_server + "/assets")
    head = page.locator("#income-section .asset-section-head")
    help_tip = head.locator(".help.tip-wide")
    expect(help_tip).to_have_count(1)
    help_tip.scroll_into_view_if_needed()
    help_tip.hover()
    popover = page.locator("#tooltip-popover")
    expect(popover).to_be_visible()
    text = popover.inner_text()
    assert text == help_tip.get_attribute("data-tip")
    lines = text.split("\n")
    assert len(lines) == 7, lines
    assert all(line.endswith("。") for line in lines), lines
    assert abs(popover.bounding_box()["width"] - 420) <= 1
