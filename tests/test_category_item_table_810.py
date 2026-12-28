"""Issue #810: 分類節と項目行の表形式（案C）の型定義。

項目名自体が入力欄の画面（資産・費用）では、項目・値表へ寄せると
紺地の見出しセルに入力欄が入る。独立部品は増やさず、分類節と
項目行の変種としてパラメータ「項目行の形式：横並び／表」で分け、
表形式では紺は見出し行の列名だけに閉じ、入力欄は白地のセルに置く。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def test_design_version_bumped_to_04():
    design = _read("DESIGN.md")
    assert "version: 0.4" in design.split("---")[1]


def test_design_defines_table_variant():
    design = _read("DESIGN.md")
    start = design.index("- **分類節と項目行**")
    section = design[start:design.index("- **即時保存フォーム**", start)]
    assert "項目行の形式" in section
    assert "横並び" in section and "表" in section
    # 紺は見出し行だけ、入力欄は白地のセル（見出しセルに入れない）
    assert "見出し行" in section
    assert "白地" in section
    # 追加は最終行、削除は右端の操作列、件数・ソート・ツールバーなし
    assert "最終行" in section
    assert "操作列" in section
    assert "件数表示" in section and "ソート" in section
    # 項目・値表との切り分け（項目名が編集可能かどうか）
    assert "項目・値表" in section


def test_catalog_shows_table_variant_specimen():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    start = catalog.index("<h2>分類節と項目行</h2>")
    section = catalog[start:catalog.index("<h2>即時保存フォーム</h2>", start)]
    # 横並びと表形式の両方の実物がある
    assert "expense-row" in section
    assert "<thead>" in section
    for header in ("項目名", "金額", "操作"):
        assert f'<th scope="col">{header}</th>' in section
    # 項目名の入力欄は見出しセル（th）の中に入れない
    assert "<th" not in section.split("<tbody>")[1].split("</tbody>")[0]


def test_screen_specs_use_table_variant():
    for name in ("assets.md", "expenses.md"):
        spec = _read("docs", "screens", name)
        assert "分類節と項目行（表形式）" in spec, name
        assert "使わない（項目は入力欄の行）" not in spec, name
