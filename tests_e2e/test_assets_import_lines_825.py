"""Issue #825: 取り込み2行表示と小計位置の操作スモーク（実測）。

実ブラウザで、時点と差の始まる位置が2行でそろうこと、無い値が
「―」であること、取り込み後に時点が出て金額を手で直すと即時保存の
直後に「―」へ変わること、小計が資産・費用の両画面で表の下にあり
右端が表の右端とそろうことを座標で確認する。
"""
import re

from playwright.sync_api import expect

_GEOMETRY_JS = """
() => Array.from(document.querySelectorAll('section')).map(section => {
  const table = section.querySelector('.category-item-table');
  const row = section.querySelector('.category-subtotal-row');
  if (!table || !row) return null;
  const t = table.getBoundingClientRect();
  const r = row.getBoundingClientRect();
  const subtotal = row.querySelector('[data-subtotal-for]');
  const s = subtotal.parentElement.getBoundingClientRect();
  return {tableRight: t.right, tableBottom: t.bottom,
          rowTop: r.top, subtotalRight: s.right};
}).filter(Boolean)
"""


def _assert_subtotals_below_and_right_aligned(page, path):
    page.goto(path)
    geometry = page.evaluate(_GEOMETRY_JS)
    assert geometry, f"{path}: 小計のある分類がありません"
    for g in geometry:
        # 小計は表の下
        assert g["rowTop"] >= g["tableBottom"] - 1, g
        # 小計の右端が表の右端とそろう
        assert abs(g["subtotalRight"] - g["tableRight"]) <= 1, g
    return geometry


def test_import_lines_aligned_and_dash_then_import_and_edit(
        page, app_server):
    page.goto(app_server + "/assets")
    cells = page.locator(".asset-import-lines > span")
    expect(cells).to_have_count(8)
    # まだ取り込んでいないので時点は「―」、2行の形は保たれる
    expect(cells.nth(1)).to_have_text("―")
    expect(cells.nth(5)).to_have_text("―")
    boxes = [cells.nth(i).bounding_box() for i in range(8)]
    # 時点の値・差の見出し・差の値の始まる位置が2行でそろう
    assert abs(boxes[1]["x"] - boxes[5]["x"]) <= 1, boxes
    assert abs(boxes[2]["x"] - boxes[6]["x"]) <= 1, boxes
    assert abs(boxes[3]["x"] - boxes[7]["x"]) <= 1, boxes
    # 株の行と投資信託の行は別の行（下にある）
    assert boxes[4]["y"] > boxes[0]["y"], boxes
    # ボタンは2行表示の上
    button = page.get_by_role("button", name="保有評価額から取り込む")
    assert button.bounding_box()["y"] < boxes[0]["y"]

    # 取り込むと時点が出て、差は0円になる
    button.click()
    expect(cells.nth(1)).to_have_text(
        re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"))
    expect(cells.nth(3)).to_have_text("0円")
    expect(cells.nth(5)).to_have_text(
        re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"))
    expect(cells.nth(7)).to_have_text("0円")

    # 金額を手で直すと、即時保存の直後（再読み込みなし）に
    # 株の時点だけ「―」へ変わり、差もその場で更新される
    amount = page.get_by_label("株の金額（円）")
    current = int(amount.input_value())
    amount.fill(str(current + 1000))
    amount.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    expect(cells.nth(1)).to_have_text("―")
    expect(cells.nth(3)).to_have_text("-1,000円")
    expect(cells.nth(5)).to_have_text(
        re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"))


def test_subtotals_below_tables_right_aligned(page, app_server):
    assets = _assert_subtotals_below_and_right_aligned(
        page, app_server + "/assets")
    assert len(assets) == 3, assets
    expenses = _assert_subtotals_below_and_right_aligned(
        page, app_server + "/expenses")
    assert len(expenses) >= 1, expenses
