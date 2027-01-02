"""KPIカードの分配金・収入予想の操作スモークテスト（Issue #926）。

設定画面で新規カード「月あたり収入」の表示スイッチを実際に
操作し、保存されて再表示後も保たれること、サマリー最上段への
反映が切り替わることを実ブラウザで固定する。あわせて改名後の
「年間分配金」と全21枚の並びを確認する。
"""

from playwright.sync_api import expect


def test_income_card_toggle_reflects_on_summary(page, app_server):
    page.goto(app_server + "/settings")
    expect(page.locator("#kpi-cards tbody tr")).to_have_count(21)
    names = page.locator(
        "#kpi-cards tbody tr td:first-child").all_inner_texts()
    assert "分配金1年分期待値" not in names
    start = names.index("年間分配金")
    assert names[start:start + 4] == [
        "年間分配金", "月あたり分配金",
        "年間収入", "月あたり収入",
    ]
    switch = page.get_by_label("月あたり収入を表示", exact=True)
    expect(switch).to_be_checked()

    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        switch.click()
    expect(switch).not_to_be_checked()
    page.reload()
    expect(page.get_by_label(
        "月あたり収入を表示", exact=True)).not_to_be_checked()

    page.goto(app_server + "/summary")
    cards = page.locator(".kpis-configured .kpi .k").all_inner_texts()
    assert not any(c.startswith("月あたり収入") for c in cards)
    assert any(c.startswith("年間収入") for c in cards)

    page.goto(app_server + "/settings")
    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        page.get_by_label("月あたり収入を表示", exact=True).click()
    page.goto(app_server + "/summary")
    cards = page.locator(".kpis-configured .kpi .k").all_inner_texts()
    assert any(c.startswith("月あたり収入") for c in cards)
