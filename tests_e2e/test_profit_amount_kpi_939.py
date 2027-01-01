"""損益額表記と損益KPIカード4枚追加の操作スモークテスト（#939）。

設定画面で新規4枚の表示ON/OFF・↑↓を実際に操作し、保存されて
再読み込み後も保たれ、保有銘柄一覧へ反映されることを固定する。
あわせて列名・フィルタ名が「損益額」であること、新規カードの
「？」文案が句点で改行されることを見る。
"""

from playwright.sync_api import expect

NEW_NAMES = [
    "保有株 損益額", "保有株 損益率",
    "投資信託 損益額", "投資信託 損益率",
]


def _row_names(page):
    return page.locator(
        "#kpi-cards tbody tr td:first-child").all_inner_texts()


def test_new_profit_cards_toggle_move_and_reflect(page, app_server):
    page.goto(app_server + "/settings")
    expect(page.locator("#kpi-cards tbody tr")).to_have_count(21)
    names = _row_names(page)
    i = names.index("損益合計率")
    assert names[i + 1:i + 5] == NEW_NAMES
    # 保存なし初期値は新規4枚とも表示ON。
    for name in NEW_NAMES:
        expect(page.get_by_label(f"{name}を表示", exact=True)) \
            .to_be_checked()

    # 保有株 損益率をOFFにし、投資信託 損益額を1つ上へ移す。
    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        page.get_by_label("保有株 損益率を表示", exact=True).click()
    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        page.get_by_label("投資信託 損益額を上へ", exact=True).click()

    page.reload()
    expect(page.locator("#kpi-cards tbody tr")).to_have_count(21)
    expect(page.get_by_label("保有株 損益率を表示", exact=True)) \
        .not_to_be_checked()
    names = _row_names(page)
    assert names.index("投資信託 損益額") < names.index("保有株 損益率")

    page.goto(app_server + "/summary")
    cards = page.locator(".kpis-configured .kpi .k").all_inner_texts()
    card_names = [c.rstrip("?").strip() for c in cards]
    assert "損益合計額" in card_names
    assert "保有株 損益額" in card_names
    assert "保有株 損益率" not in card_names
    assert "投資信託 損益額" in card_names
    assert "投資信託 損益率" in card_names
    # 新規カードの「？」は句点で改行し、読点で改行しない。
    tip = page.locator(
        ".kpi", has_text="保有株 損益額").locator(".help") \
        .first.get_attribute("data-tip")
    assert "。\n" in tip
    assert "、\n" not in tip
    # 列名・フィルタ名は「損益額」（銘柄一覧側）。
    page.goto(app_server + "/")
    expect(page.locator('th[data-sort="pnl"]')).to_have_text("損益額")
    expect(page.locator('th[data-sort="profit_yen"]')) \
        .to_have_text("損益額")
