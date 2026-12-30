"""Issue #890: 年次推移表のラベルと列の色の操作スモーク。

見出し横のラベル（線見本＋組み合わせ名、「編集中」なし）と、
対象の列の色付け・枠線が描画されること、組み合わせを切り替え
るとラベルと色が追随すること、下書き編集で表の近くに
「● 未保存（下書きでプレビュー中）」が出ることを実ブラウザで
確認する。
"""
from playwright.sync_api import expect

# chart-palette 6番目（緑 #66a03c、案B #897）と8番目（錆 #b0562f）の rgb 表記。
GREEN = "rgb(102, 160, 60)"
RUST = "rgb(176, 86, 47)"


def _border_colors(page, selector):
    return page.locator(selector).evaluate_all(
        "els => els.map(el => getComputedStyle(el).borderTopColor)")


def test_annual_table_label_and_column_color(page, app_server):
    page.goto(app_server + "/asset-trend-graph")
    label = page.locator("#table-series-label")
    expect(label).to_be_visible()
    expect(page.locator("#table-series-name")).to_have_text(
        "「組み合わせ1」")
    # 「編集中」の表示は付けない。
    assert "編集中" not in label.inner_text()
    assert _border_colors(
        page, "#table-series-label .series-line-sample") == [GREEN]
    # 年間出費・公的年金収入・対象の総資産の見出しが色付きで、
    # 総資産の列には枠線が付く。
    expect(page.locator(
        "#yearly-head th.series-col-head")).to_have_count(3)
    expect(page.locator(
        "#yearly-head th.series-col-frame")).to_have_count(1)
    expect(page.locator(
        "#yearly-body td.series-col-frame").first).to_be_visible()
    # 他の総資産の見出しには線見本だけが付く。対象の見出し内の
    # 線見本は地色に対して見えるよう白で薄めた色になる（#889）。
    assert _border_colors(
        page, "#yearly-head .series-line-sample") == [
            "color(srgb 0.73 0.832353 0.655882)", RUST]
    expect(page.locator("#table-sub")).to_contain_text(
        "色の付いた列（年間出費・公的年金収入・総資産）は"
        "「組み合わせ1」の値です")
    expect(page.locator("#table-dirty")).to_be_hidden()
    # 1つ目の緑は「グラフに表示」チェック・凡例・カード内併記・
    # 見出し横ラベルで共通（#897。表の列は上の見出し色で確認）。
    assert _border_colors(
        page, "#visible-list .trend-line-sample")[0] == GREEN
    assert _border_colors(
        page, "#legend .trend-line-sample")[0] == GREEN
    assert _border_colors(
        page,
        "#kpi-area .kpi:first-child .trend-line-sample")[0] == GREEN

    # 組み合わせを切り替えるとラベルと色が追随する。
    page.locator("#combo-switch").select_option(index=1)
    expect(page.locator("#table-series-name")).to_have_text(
        "「組み合わせ2」")
    assert _border_colors(
        page, "#table-series-label .series-line-sample") == [RUST]

    # 下書き編集で未保存表示が表の近くにも出る。
    page.locator("#edit-yield-main").fill("1.5")
    page.locator("#edit-yield-main").blur()
    expect(page.locator("#table-dirty")).to_be_visible()
    expect(page.locator("#table-dirty")).to_have_text(
        "● 未保存（下書きでプレビュー中）")
