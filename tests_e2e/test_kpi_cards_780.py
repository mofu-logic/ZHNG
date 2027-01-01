"""KPIカード設定の操作スモークテスト（Issue #780）。

設定画面で表示スイッチ・↑↓・1行の表示項目数を実際に操作し、
保存されて再表示後も保たれること、サマリー最上段に反映される
ことを実ブラウザで固定する。あわせて月あたり配当（税引き後）
の目標入力から年間・税引き前／税引き後が埋まることも見る。
"""

from playwright.sync_api import expect


def _row_names(page):
    return page.locator(
        "#kpi-cards tbody tr td:first-child").all_inner_texts()


def test_kpi_card_toggle_move_and_columns(page, app_server):
    page.goto(app_server + "/settings")
    expect(page.locator("#kpi-cards tbody tr")).to_have_count(21)
    names = _row_names(page)
    assert names[0] == "評価額合計"
    # 追加カードは初期OFF、先頭の↑と末尾の↓は押せない。
    switch = page.get_by_label("評価額合計を表示", exact=True)
    expect(switch).not_to_be_checked()
    expect(page.get_by_label("評価額合計を上へ", exact=True)).to_be_disabled()
    expect(page.get_by_label("保有株 優待込み利回りを下へ")) \
        .to_be_disabled()

    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        switch.click()
    expect(switch).to_be_checked()
    expect(page.locator("#kpi-card-count")).to_contain_text(
        "21 枚中 17 枚")

    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        page.get_by_label("評価額合計を下へ", exact=True).click()
    assert _row_names(page)[:2] == ["保有株 評価額合計", "評価額合計"]

    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        page.locator("#kpi-columns").select_option("5")

    page.reload()
    expect(page.locator("#kpi-cards tbody tr")).to_have_count(21)
    assert _row_names(page)[:2] == ["保有株 評価額合計", "評価額合計"]
    expect(page.get_by_label("評価額合計を表示", exact=True)).to_be_checked()
    expect(page.locator("#kpi-columns")).to_have_value("5")

    page.goto(app_server + "/summary")
    cards = page.locator(".kpis-configured .kpi .k").all_inner_texts()
    # ラベルには「？」が付くため、カード名の前方一致で見る。
    assert cards[0].startswith("保有株 評価額合計")
    assert cards[1].startswith("評価額合計")
    style = page.locator(".kpis-configured").get_attribute("style")
    assert "--kpi-columns: 5" in style


def test_monthly_dividend_target_links_others(page, app_server):
    page.goto(app_server + "/settings")
    monthly = page.locator('[name="target_monthly_dividend"]')
    after = page.locator('[name="target_dividend_after_tax"]')
    total = page.locator('[name="target_dividend_total"]')
    expect(monthly).to_be_editable()
    monthly.fill("100000")
    # 入力中から税引き後・税引き前が埋まる。
    expect(after).to_have_value("1200000")
    assert total.input_value() != "1200000"
    with page.expect_response(
            lambda r: r.url.endswith("/api/v1/settings")
            and r.request.method == "PUT"):
        monthly.blur()
    page.reload()
    expect(page.locator('[name="target_monthly_dividend"]')) \
        .to_have_value("100000")
    expect(page.locator('[name="target_dividend_after_tax"]')) \
        .to_have_value("1200000")
