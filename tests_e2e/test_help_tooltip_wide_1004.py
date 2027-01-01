"""「？」吹き出し420px変種（#1004）の実ブラウザ確認。

部品見本の420px見本（.help.tip-wide）にホバーすると共有 popover が
420px幅で出て、通常の見本では270pxに戻ること、狭い画面では画面幅内に
収まり横スクロールが出ないことを固定する。
"""
from playwright.sync_api import expect


def test_wide_help_tip_is_420px_and_normal_stays_270px(page, app_server):
    page.goto(app_server + "/component-catalog")
    popover = page.locator("#tooltip-popover")
    wide = page.locator(".help.tip-wide").first
    wide.scroll_into_view_if_needed()
    wide.hover()
    expect(popover).to_be_visible()
    assert popover.inner_text() == wide.get_attribute("data-tip")
    assert abs(popover.bounding_box()["width"] - 420) <= 1
    normal = page.locator(".help:not(.tip-wide)").first
    normal.scroll_into_view_if_needed()
    normal.hover()
    expect(popover).to_be_visible()
    assert abs(popover.bounding_box()["width"] - 270) <= 1
    wide.scroll_into_view_if_needed()
    wide.hover()
    expect(popover).to_be_visible()
    assert abs(popover.bounding_box()["width"] - 420) <= 1


def test_wide_help_tip_fits_narrow_viewport(page, app_server):
    page.set_viewport_size({"width": 375, "height": 800})
    page.goto(app_server + "/component-catalog")
    popover = page.locator("#tooltip-popover")
    wide = page.locator(".help.tip-wide").first
    wide.scroll_into_view_if_needed()
    # 部品見本ページ自体の表による横スクロールとは分け、吹き出しを
    # 出すことで横スクロールが増えないことを見る。
    before = page.evaluate("document.documentElement.scrollWidth")
    wide.hover()
    expect(popover).to_be_visible()
    box = popover.bounding_box()
    assert box["x"] >= 0
    assert box["x"] + box["width"] <= 375
    assert page.evaluate(
        "document.documentElement.scrollWidth") == before
