"""Issue #866: 資産推移グラフの線の色（案A）の操作スモーク。

組み合わせを最大5つまで増やし、「グラフに表示」チェックの
線見本・凡例・カード内併記の色が、chart-palette の間引き5色
（緑／錆／青緑／紫／琥珀。先頭は #897 で紺から案Bの緑へ変更）の
並び順で描画されることを
実ブラウザで確認する。
"""
from playwright.sync_api import expect

# #66a03c／#b0562f／#2e8b8b／#7a5fa0／#d99a2b の描画後の rgb 表記。
EXPECTED_RGB = [
    "rgb(102, 160, 60)",
    "rgb(176, 86, 47)",
    "rgb(46, 139, 139)",
    "rgb(122, 95, 160)",
    "rgb(217, 154, 43)",
]


def _sample_colors(page, selector):
    return page.locator(selector).evaluate_all(
        "els => els.map(el => getComputedStyle(el).borderTopColor)")


def test_asset_trend_line_colors_rendered(page, app_server):
    page.goto(app_server + "/asset-trend-graph")
    switch = page.locator("#combo-switch")
    expect(switch.locator("option")).to_have_count(2)

    # 組み合わせを最大5つまで増やす（名前入力ダイアログ経由、#880）。
    add = page.get_by_role("button", name="名前をつけて追加")
    for count in (3, 4, 5):
        add.click()
        page.get_by_role("button", name="追加", exact=True).click()
        expect(switch.locator("option")).to_have_count(count)
    expect(page.locator(
        "#visible-list .trend-line-sample")).to_have_count(5)

    # 「グラフに表示」チェックの線見本。
    assert _sample_colors(
        page, "#visible-list .trend-line-sample") == EXPECTED_RGB
    # 凡例の線見本。
    assert _sample_colors(
        page, "#legend .trend-line-sample") == EXPECTED_RGB
    # カード内併記（先頭カード）の線見本。
    assert _sample_colors(
        page,
        "#kpi-area .kpi:first-child .trend-line-sample",
    ) == EXPECTED_RGB
