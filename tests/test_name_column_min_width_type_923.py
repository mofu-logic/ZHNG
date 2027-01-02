"""Issue #923 表の型に名前列の最小幅280pxを定義する（ルール変更）。

銘柄名列・ファンド名列（コードと名前を1列に置く銘柄列を含む）は
最小幅280pxとし、折り返しなしにはしない。収まらない場合は表全体の
横スクロールで対応する。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_design_defines_name_column_min_width():
    design = _read("DESIGN.md")
    front = design.split("---")[1]
    assert "version: 2.4" in front
    assert "name-column-min-width: 280px" in front
    for phrase in (
        "| 名前列の最小幅 |",
        "銘柄名列・ファンド名列",
        "コードと名前を1列に置く「銘柄」列",
        "`spacing.name-column-min-width`（280px）とする",
        "折り返しなしにはしない",
        "表全体の横スクロール",
    ):
        assert phrase in design, phrase


def test_catalog_spec_follows_name_column_min_width():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    assert "名前列の最小幅" in catalog
    assert "280px" in catalog
