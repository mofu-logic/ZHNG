"""Issue #832: 資産の保有評価額取り込みで再読み込みしないこと。

取り込みAPIは資産全体の表示（金額・小計・合計・取り込み時点・差）
を返すため、その場で反映できる。再読み込みは画面がブレて見える。
"""
from playwright.sync_api import expect


def test_assets_import_in_place(page, app_server):
    page.goto(app_server + "/assets")
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)
    total_before = page.locator("#asset-total").inner_text()
    page.get_by_role("button", name="保有評価額から取り込む").click()
    # 取り込み時点が出て、合計が保有評価額分だけ増える
    cells = page.locator(".asset-import-lines > span")
    expect(cells.nth(1)).not_to_have_text("―")
    expect(page.locator("#asset-total")).not_to_have_text(total_before)
    assert navs == [], navs
    # 金額欄も取り込み値に追随し、その後の即時保存が効く
    amount = page.get_by_label("株の金額（円）")
    expect(amount).not_to_have_value("0")
