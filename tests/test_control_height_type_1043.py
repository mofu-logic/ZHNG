"""Issue #1043 操作要素の高さの段をデザイン定義にルール化する。

同行する選択欄・入力欄・ボタンは役割の段ごとに高さをそろえる。
標準段は spacing.control-height（33px）、小段は
spacing.control-height-small（24px）。フィルタの既存定義
（56／32／22／16px）は変えない。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_design_defines_control_height_tiers():
    design = _read("DESIGN.md")
    front = design.split("---")[1]
    assert "version: 2.4" in front
    assert "control-height: 33px" in front
    assert "control-height-small: 24px" in front
    for phrase in (
        "`spacing.control-height`（33px）",
        "`spacing.control-height-small`（24px）",
        "同じ行に並ぶ",
        "標準段のボタンと同行する選択欄",
        "ラベルの字形",
        "横幅は",
    ):
        assert phrase in design, phrase


def test_catalog_spec_follows_control_height():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    assert "標準段33px" in catalog
    assert "小段24px" in catalog
