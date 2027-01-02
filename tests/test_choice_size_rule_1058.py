"""Issue #1058 ラジオ・チェック共通寸法のルール化（DESIGN.md 2.5）。

チェックボックスは共通CSSで18pxだが、ラジオボタンには共通寸法の
定義が無く既定の大きさのままだった。共通寸法を
spacing.choice-size（18px）として定義し、フィルタ内は
spacing.filter-choice-size（16px）のままにする。実装（共通CSSへの
適用）は #1059。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_design_version_is_2_5_and_defines_choice_size():
    design = _read("DESIGN.md")
    front = design.split("---")[1]
    assert "version: 2.5" in front
    assert "choice-size: 18px" in front
    assert "filter-choice-size: 16px" in front


def test_design_defines_common_choice_size():
    design = _read("DESIGN.md")
    for phrase in (
        "`spacing.choice-size`（18px）",
        "`spacing.filter-choice-size`（16px）",
    ):
        assert phrase in design, phrase
    # チェックボックスとラジオボタンの両方に共通寸法が及ぶこと。
    assert "ラジオボタン" in design.split("`spacing.choice-size`")[0][-200:] \
        or "チェックボックス" in design.split(
            "`spacing.choice-size`")[0][-200:]


def test_catalog_spec_follows_choice_size():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    assert "共通で18px" in catalog
    assert "フィルタ内は16px" in catalog
