"""Issue #1044 リスト項目とボタンの高さが段ごとにそろうこと。

標準段33px（主・副・危険ボタン、タブ、大きめ入力欄、標準段の
ボタンと同行する選択欄）と小段24px（行内ボタン、通常の入力欄・
選択欄）を、描画結果の高さで固定する。フィルタは既存の型
（外形56px・内側32px）のままであることも確認する。
"""


def _heights(page, selectors):
    return page.evaluate(
        """(selectors) => selectors.map((s) => {
          const el = [...document.querySelectorAll(s)]
            .find((e) => e.getBoundingClientRect().height > 0);
          return el ? Math.round(el.getBoundingClientRect().height) : null;
        })""",
        selectors,
    )


def test_asset_trend_standard_tier(page, app_server):
    page.goto(app_server + "/asset-trend-graph")
    page.wait_for_selector("#combo-switch option", state="attached")
    heights = _heights(page, [
        "#combo-switch", "#combo-name", "#add-combo",
        "#overwrite-combo", "#delete-combo", "#edit-asset",
        "#edit-start-age",
    ])
    assert heights == [33] * len(heights), heights


def test_save_bar_and_execution_row_selects(page, app_server):
    page.goto(app_server + "/assets")
    heights = _heights(page, [
        "#saved-asset-select", "#saved-asset-save-as",
        "#saved-income-select", "#saved-income-save-as",
    ])
    assert heights == [33] * len(heights), heights
    # 表の行内は小段でそろう（入力欄・削除ボタン・＋ボタン）
    small = _heights(page, [
        ".asset-name", ".asset-amount", "td .delbtn", ".asset-add",
    ])
    assert small == [24] * len(small), small

    page.goto(app_server + "/expenses")
    heights = _heights(page, [
        "[data-save-select]", ".expense-save-bar button",
    ])
    assert heights == [33, 33], heights
    small = _heights(page, [
        ".expense-name", "td .delbtn",
        ".expense-add",
    ])
    assert small == [24] * len(small), small

    page.goto(app_server + "/data")
    heights = _heights(page, [
        "#benefit-fetch-connection", "#benefit-fetch-btn",
        "#ir-check-connection", "#ir-check-btn",
    ])
    assert heights == [33] * len(heights), heights


def test_row_buttons_and_filter_heights(page, app_server):
    page.goto(app_server + "/component-catalog")
    # ↑／↓も文字の行内ボタンと同じ小段の高さ
    heights = _heights(page, [
        "#catalog-row-reorder .rowbtn",
        "#catalog-row-reorder .delbtn",
        "#catalog-row-reorder [data-move-direction=down]",
    ])
    assert heights == [24, 24, 24], heights
    # 実行操作行の選択欄とボタンは標準段
    heights = _heights(page, [".conn-select", "#catalog-filter-clear"])
    assert heights[0] == 33, heights
    # フィルタは既存の型のまま（外形56px・内側32px）
    assert heights[1] == 56, heights
    inner = _heights(page, [".filters input", ".filters > label"])
    assert inner == [32, 56], inner
