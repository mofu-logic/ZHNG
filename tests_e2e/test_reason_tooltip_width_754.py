"""理由のような重いテキスト用ツールチップ600px（#754）の実ブラウザ確認。

部品見本の600px用の見本（.memo-tip-wide）にホバーすると共有
popover が600px幅で出て、軽量なメモの見本では300pxに戻ることを
固定する。AIスクリーニング画面の理由セル自体は実行結果が保存
されないため、同じ形の見本で幅の切り替えを確認する。
"""
from playwright.sync_api import expect


def test_wide_memo_tip_is_600px_and_light_stays_300px(page, app_server):
    page.goto(app_server + "/component-catalog")
    popover = page.locator("#tooltip-popover")
    wide = page.locator(".memo-tip-wide").first
    wide.scroll_into_view_if_needed()
    wide.hover()
    expect(popover).to_be_visible()
    assert popover.inner_text() == wide.get_attribute("data-tip")
    assert abs(popover.bounding_box()["width"] - 600) <= 1
    # 軽量なメモ側は300pxのまま（波及していない）。
    light = page.locator(".memo-tip:not(.memo-tip-wide)").first
    light.scroll_into_view_if_needed()
    light.hover()
    expect(popover).to_be_visible()
    assert popover.inner_text() == light.get_attribute("data-tip")
    assert abs(popover.bounding_box()["width"] - 300) <= 1
    # 再び広い側へ戻すと600pxになる（クラスの付け外しが効く）。
    wide.scroll_into_view_if_needed()
    wide.hover()
    expect(popover).to_be_visible()
    assert abs(popover.bounding_box()["width"] - 600) <= 1
