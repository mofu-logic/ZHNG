"""Issue #1036: 年間収入の「？」吹き出しが420px幅で描画されること。

見出しの「？」にホバーすると共有 popover が長い説明用の420px幅で
出て、本文が data-tip と一致することを固定する。位置（見出しの
すぐ隣）は #1031 の E2E が固定済み。
"""
from playwright.sync_api import expect


def test_income_help_popover_is_420px(page, app_server):
    page.goto(app_server + "/assets")
    head = page.locator("#income-section .asset-section-head")
    help_tip = head.locator(".help.tip-wide")
    expect(help_tip).to_have_count(1)
    help_tip.scroll_into_view_if_needed()
    help_tip.hover()
    popover = page.locator("#tooltip-popover")
    expect(popover).to_be_visible()
    assert popover.inner_text() == help_tip.get_attribute("data-tip")
    assert abs(popover.bounding_box()["width"] - 420) <= 1
