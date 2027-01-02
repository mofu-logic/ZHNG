"""Issue #905 KPIカードの型にグリッド等分割を定義する（ルール変更）。

サマリー最上段のKPIカードは（表示先は #1021）、1行の表示項目数の設定値を列数にした
グリッド等分割とし、上下段ともに幅をそろえる。「？」はラベルの
右隣に置く。資産と収入・費用と税金の合計カードと資産推移グラフの
カードは対象外のままにする。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_design_defines_kpi_grid_equal_division():
    design = _read("DESIGN.md")
    assert "version: 2.5" in design.split("---")[1]
    assert "グリッド等分割" in design
    assert "設定値を列数" in design
    assert "上下段" in design
    assert "「？」はラベルの右隣" in design


def test_catalog_shows_configured_kpi_grid_specimen():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    assert "kpis-configured" in catalog
    assert "kpis-columns-4" in catalog


def test_css_configured_kpis_use_grid_and_help_next_to_label():
    css = _read("web", "app", "static", "app.css")
    assert ".kpis-configured { display: grid;" in css
    assert "auto-fill" in css
    assert ".kpis-configured .kpi .help { margin-left: 0; }" in css
