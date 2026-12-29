"""Issue #825: 資産画面の取り込み2行表示と小計の表の下への移動。

仕様（モック合意）:
- 「保有評価額から取り込む」ボタンの下に、株・投資信託で1行ずつ
  取り込んだ時点と現在の評価額との差を見せる。文言は現行のまま、
  時点と差の始まる位置を2行でそろえる（列そろえの格子）。
- 無い値（時点が無い、項目が無く差が無い）は「―」と表示し、
  2行の形を保つ。差は灰色のまま符号だけ。ボタンはそのまま。
- 小計は資産・費用の両画面（全分類）で表の下へ移し、表の右端に
  合わせる。文言・計算は変えない。
"""
import re

from bs4 import BeautifulSoup


def _soup(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text
    return BeautifulSoup(r.text, "html.parser")


def _import_cells(soup):
    lines = soup.select_one(".asset-import-lines")
    assert lines is not None, "取り込み2行表示がありません"
    return [c.get_text(strip=True) for c in lines.find_all(
        ["span"], recursive=False)]


def test_import_lines_show_dash_when_not_imported(client):
    soup = _soup(client, "/assets")
    cells = _import_cells(soup)
    assert cells[0] == "株へ取り込んだ時点："
    assert cells[1] == "―"
    assert cells[2] == "現在の保有評価額との差："
    assert re.fullmatch(r"[+-]?[\d,]+円", cells[3]), cells
    assert cells[4] == "投資信託へ取り込んだ時点："
    assert cells[5] == "―"
    assert cells[6] == "現在の投資信託評価額との差："
    assert re.fullmatch(r"[+-]?[\d,]+円", cells[7]), cells
    # ボタンの下、表の上にある
    html = str(soup)
    assert (html.index("保有評価額から取り込む")
            < html.index("asset-import-lines")
            < html.index("category-item-table"))


def test_import_lines_show_timestamp_and_zero_diff_after_import(client):
    r = client.post("/api/v1/asset-items/import-stock-value")
    assert r.status_code == 200, r.text
    soup = _soup(client, "/assets")
    cells = _import_cells(soup)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", cells[1]), cells
    assert cells[3] == "0円"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", cells[5]), cells
    assert cells[7] == "0円"


def test_import_lines_keep_shape_when_stock_item_missing(client, db):
    view = client.get("/api/v1/asset-items").json()
    stock = [i for c in view["categories"] for i in c["items"]
             if i["kind"] == "stock"][0]
    db.execute("DELETE FROM asset_items WHERE id = %s", (stock["id"],))
    db.commit()
    soup = _soup(client, "/assets")
    cells = _import_cells(soup)
    # 項目が無くても行は消えず、時点も差も「―」
    assert cells[0] == "株へ取り込んだ時点："
    assert cells[1] == "―"
    assert cells[2] == "現在の保有評価額との差："
    assert cells[3] == "―"


def test_manual_edit_clears_imported_at_to_dash(client):
    client.post("/api/v1/asset-items/import-stock-value")
    view = client.get("/api/v1/asset-items").json()
    stock = [i for c in view["categories"] for i in c["items"]
             if i["kind"] == "stock"][0]
    r = client.put(f"/api/v1/asset-items/{stock['id']}", json={
        "name": stock["name"],
        "amount_yen": stock["amount_yen"] + 1,
        "monthly_contribution_yen": stock["monthly_contribution_yen"],
    })
    assert r.status_code == 200, r.text
    cells = _import_cells(_soup(client, "/assets"))
    assert cells[1] == "―"
    # 投資信託の時点は残る
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", cells[5]), cells


def _assert_subtotals_below_tables(soup, section_class, head_class):
    sections = soup.select(f"section.{section_class}")
    assert sections, section_class
    for section in sections:
        head = section.select_one(f".{head_class}")
        assert head is not None
        # 見出し行に小計を置かない
        assert head.select_one("[data-subtotal-for]") is None
        block = section.select_one(".category-item-block")
        assert block is not None, "表と小計の塊がありません"
        table = block.select_one(".category-item-table")
        row = block.select_one(".category-subtotal-row")
        assert table is not None and row is not None
        # 小計は表の下（文書順で表の後）
        assert list(block.descendants).index(table) < list(
            block.descendants).index(row)
        assert row.select_one("[data-subtotal-for]") is not None


def test_assets_subtotals_below_tables(client):
    soup = _soup(client, "/assets")
    _assert_subtotals_below_tables(
        soup, "asset-section", "asset-section-head")
    # 小計の文言は現行のまま
    for el in soup.select(".category-subtotal-row .asset-subtotal"):
        assert el.get_text(strip=True).startswith("小計")


def test_expenses_subtotals_below_tables(client):
    soup = _soup(client, "/expenses")
    _assert_subtotals_below_tables(
        soup, "expense-section", "expense-section-head")
    labels = [el.get_text(strip=True) for el in
              soup.select(".category-subtotal-row .expense-subtotal")]
    # 生活費・税・社会保険は年額換算、住居費・個別費用は開始時の
    # 年額（Issue #854）
    assert labels[0].startswith("小計（年額換算）")
    assert labels[1].startswith("小計（開始時の年額・費用合計に含めます）")
    assert labels[2].startswith("小計（年額換算）")
