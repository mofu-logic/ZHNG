"""Issue #1044 操作要素の高さを段ごとに固定する（実装）。

標準段33px・小段24px（DESIGN.md「操作要素の高さ」）を app.css の
各部品に固定し、フィルタの既存定義（56／32／22px）を変えない。
描画での実測は tests_e2e/test_control_height_1044.py。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "web/app/static/app.css").read_text(encoding="utf-8")


def _rule(selector):
    bodies = re.findall(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert bodies, selector
    return " ".join(bodies)


def test_standard_tier_height():
    for selector in ("button, .btn", ".tab", ".conn-select",
                     ".asset-save-bar select, .expense-save-bar select"):
        assert "height: 33px" in _rule(selector), selector
    lg = _rule('.lg-field select, .lg-field input[type="text"], '
               '.lg-field input[type="number"]')
    assert "height: 33px" in lg


def test_small_tier_height():
    for selector in (".delbtn, .cancelbtn", ".rowbtn"):
        assert "height: 24px" in _rule(selector), selector
    inputs = _rule('input[type="text"], input[type="number"], '
                   'input[type="date"], input[type="time"], '
                   'input[type="url"], input[type="password"], select')
    assert "height: 24px" in inputs


def test_filter_heights_unchanged():
    assert "height: 56px" in _rule(".filters > button")
    assert "height: 32px" in CSS
    assert "height: 22px" in CSS
