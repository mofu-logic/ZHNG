"""Issue #803: 項目・値表へ寄せた設定画面・部品見本の操作スモーク（E2E）。

合意した見え方（モック settings-kv-table-th-mock-803）を実描画で固定し、
あわせて主要操作（設定の即時保存・スイッチ切替）が th 化・枠追加後も
完了まで通ることを確認する。ビューポートは conftest の 1280px 固定
（最小幅の想定と揃える）。
"""

from playwright.sync_api import expect

EXPECTED_SWITCH_INSET_PX = 14
TOLERANCE_PX = 1


def _switch_insets(page):
    return page.locator("td.switch-cell input.switch").evaluate_all(
        """(els) => els.map(el => {
          const r = el.getBoundingClientRect();
          const cell = el.closest('td').getBoundingClientRect();
          return cell.right - r.right;
        })"""
    )


def _assert_no_page_overflow(page):
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - window.innerWidth"
    )
    assert overflow <= 1, f"ページ全体が横にはみ出しています: {overflow}px"


def test_settings_general_kv_table_operates(page, app_server):
    """一般タブ: KPI・優待が th＋枠になり、数値の即時保存が通る。"""
    page.goto(app_server + "/settings?tab=general")
    heads = page.locator("form#settings-form th[scope='row']")
    expect(heads).to_have_count(8)
    # 先頭行（KPI・優待の2表）だけ kv-head、枠は最大幅640px。
    expect(page.locator("form#settings-form th.kv-head")).to_have_count(2)
    wraps = page.locator("form#settings-form .tblwrap.maxw-640")
    expect(wraps).to_have_count(2)
    # 項目名は折り返さず1行（13px・行間1.6で高さ約21px以下）。
    label_heights = heads.locator("label").evaluate_all(
        "(els) => els.map(el => el.getBoundingClientRect().height)"
    )
    assert all(h <= 24 for h in label_heights), label_heights
    _assert_no_page_overflow(page)

    field = page.locator("input[name='benefit_deadline_alert_days']")
    before = field.input_value()
    field.fill(str(int(before) + 1))
    with page.expect_response(
        lambda r: r.request.method == "PUT" and "/api/v1/settings" in r.url
    ) as response_info:
        field.press("Tab")
    assert response_info.value.ok
    expect(page.locator(".toast")).to_be_visible()


def test_settings_system_kv_table_operates(page, app_server):
    """システムタブ: ログ・OTel・開発者向けが th＋枠になり、
    スイッチ右端14pxのまま即時保存が通る。"""
    page.goto(app_server + "/settings?tab=system")
    heads = page.locator("form#settings-form th[scope='row']")
    expect(heads).to_have_count(4)
    expect(page.locator("form#settings-form th.kv-head")).to_have_count(3)
    expect(page.locator("form#settings-form .tblwrap")).to_have_count(3)
    for inset in _switch_insets(page):
        assert abs(inset - EXPECTED_SWITCH_INSET_PX) <= TOLERANCE_PX, inset
    _assert_no_page_overflow(page)

    switch = page.locator("input.switch[name='swagger_enabled']")
    was_checked = switch.is_checked()
    with page.expect_response(
        lambda r: r.request.method == "PUT" and "/api/v1/settings" in r.url
    ) as response_info:
        switch.click()
    assert response_info.value.ok
    expect(page.locator(".toast")).to_be_visible()
    assert switch.is_checked() != was_checked


def test_catalog_kv_tables_operate(page, app_server):
    """部品見本: スイッチ・行操作セルが行見出し化のみ（theadなし）で、
    スイッチ切替ができ、右端14pxが保たれる。"""
    page.goto(app_server + "/component-catalog")
    on_head = page.locator("th[scope='row']", has_text="見本の設定（オン）")
    expect(on_head).to_have_count(1)
    expect(on_head).to_have_class("kv-head")
    row_head = page.locator("th[scope='row']", has_text="見本の行")
    expect(row_head).to_have_count(1)
    expect(row_head).to_have_class("kv-head")
    for head in (on_head, row_head):
        has_thead = head.evaluate(
            "el => el.closest('table').querySelector('thead') !== null"
        )
        assert not has_thead
    for inset in _switch_insets(page):
        assert abs(inset - EXPECTED_SWITCH_INSET_PX) <= TOLERANCE_PX, inset
    _assert_no_page_overflow(page)

    switch = page.locator("#catalog-switch-on")
    expect(switch).to_be_checked()
    switch.click()
    expect(switch).not_to_be_checked()
    # 行操作セルのボタンが操作できる（↓は有効・↑は無効のまま）。
    row = row_head.locator("xpath=ancestor::tr[1]")
    expect(row.get_by_role("button", name="見本の行を上へ")).to_be_disabled()
    row.get_by_role("button", name="見本の行を下へ").click()
