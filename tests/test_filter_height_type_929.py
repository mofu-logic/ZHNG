"""Issue #929 フィルタの型に高さ56pxの外形統一を定義する（ルール変更）。

フィルタ項目（チップ）の外形の高さは1行・2行とも56pxに統一し、
入力欄・selectは32px、「フィルタをクリア」は56px、チェック・
ラジオは16pxにそろえる（モック案C「外形を完全統一」）。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_design_defines_filter_height():
    design = _read("DESIGN.md")
    front = design.split("---")[1]
    assert "version: 2.2" in front
    assert "filter-height: 56px" in front
    assert "filter-input-height: 32px" in front
    assert "filter-range-input-height: 22px" in front
    assert "filter-choice-size: 16px" in front
    for phrase in (
        "`spacing.filter-height`（56px）",
        "1行の項目も2行の項目",
        "1行の項目の入力欄・",
        "`spacing.filter-input-height`（32px）",
        "`spacing.filter-range-input-height`（22px）",
        "`spacing.filter-choice-size`（16px）",
        "「フィルタをクリア」ボタンの高さも",
    ):
        assert phrase in design, phrase


def test_catalog_spec_follows_filter_height():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    assert "56px" in catalog
    assert "32px" in catalog
    assert "22px" in catalog
    assert "16px" in catalog
    assert "「フィルタをクリア」も56px" in catalog
