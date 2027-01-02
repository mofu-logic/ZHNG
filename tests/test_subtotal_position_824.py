"""Issue #824: 分類節と項目行の小計位置の定義（ルール変更）。

小計の合わせ方は「表の下へ移す」案が選ばれた。横並び形式は
見出しと同じ行で右寄せのまま、表形式は小計を表の下へ置き
表の右端に合わせる。DESIGN.md と部品見本の両方に定義する。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def _design_section():
    design = _read("DESIGN.md")
    start = design.index("- **分類節と項目行**")
    return design[start:design.index("- **即時保存フォーム**", start)]


def _catalog_section():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    start = catalog.index("<h2>分類節と項目行</h2>")
    return catalog[start:catalog.index("<h2>即時保存フォーム</h2>", start)]


def test_design_version_bumped():
    design = _read("DESIGN.md")
    assert "version: 2.5" in design.split("---")[1]


def test_design_defines_subtotal_position_by_form():
    section = _design_section()
    # 横並び形式は見出しと同じ行で右寄せのまま
    assert "横並び" in section
    assert "右寄せ" in section
    # 表形式は小計を表の下へ置き、表の右端に合わせる
    assert "表形式では" in section
    assert "表の下" in section
    assert "表の右端" in section


def test_catalog_spec_mentions_subtotal_position():
    section = _catalog_section()
    assert "表形式" in section
    assert "表の下" in section
    assert "表の右端" in section


def test_catalog_table_specimen_subtotal_below_table():
    section = _catalog_section()
    table_part = section.split("表形式の実物", 1)[1]
    # 表形式の実物では小計は表（</table>）より後にある
    assert table_part.index("</table>") < table_part.index("expense-subtotal")
    # 見出し行の中に小計を置かない
    head = table_part.split("category-item-table", 1)[0]
    assert "expense-subtotal" not in head


def test_catalog_horizontal_specimen_subtotal_in_head():
    section = _catalog_section()
    horizontal_part = section.split("表形式の実物", 1)[0]
    # 横並びの実物は見出し行に小計を置く形のまま
    head_start = horizontal_part.index("expense-section-head")
    assert "expense-subtotal" in horizontal_part[head_start:]
