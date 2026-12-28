"""Issue #745: 部品見本の行の並び替え操作（↑／↓）見本の操作スモーク。

見本はダミーの処理で実際に動き、隣の行と入れ替わること、端に
来た方向のボタンが無効化されること、フォーカスが移動した行に
残る（端では反対向きへ移る）ことを実ブラウザで固定する。
"""

from playwright.sync_api import expect

ROWS = "#catalog-row-reorder tbody tr"


def _row_names(page):
    return page.locator(ROWS).evaluate_all(
        "rows => rows.map(r => r.cells[0].textContent.trim())"
    )


def test_catalog_row_reorder_sample_moves_rows(page, app_server):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(app_server + "/component-catalog")

    expect(page.locator(ROWS)).to_have_count(3)
    assert _row_names(page) == ["見本の項目1", "見本の項目2", "見本の項目3"]
    expect(
        page.get_by_role("button", name="見本の項目1を上へ")
    ).to_be_disabled()
    expect(
        page.get_by_role("button", name="見本の項目3を下へ")
    ).to_be_disabled()

    # 項目2を上へ: 先頭に来て↑が無効化され、フォーカスは
    # 反対向き（項目2を下へ）へ移る。
    page.get_by_role("button", name="見本の項目2を上へ").click()
    assert _row_names(page) == ["見本の項目2", "見本の項目1", "見本の項目3"]
    expect(
        page.get_by_role("button", name="見本の項目2を上へ")
    ).to_be_disabled()
    expect(
        page.get_by_role("button", name="見本の項目2を下へ")
    ).to_be_focused()

    # 項目2を下へ戻す: フォーカスは押したボタンに残る。
    page.get_by_role("button", name="見本の項目2を下へ").click()
    assert _row_names(page) == ["見本の項目1", "見本の項目2", "見本の項目3"]
    expect(
        page.get_by_role("button", name="見本の項目2を下へ")
    ).to_be_focused()
    assert errors == [], f"操作でエラーが出ました: {errors}"
