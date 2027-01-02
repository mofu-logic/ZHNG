"""Issue #1054 保有モードの追加・インポートボタンの寸法統一。

#1054では保有モードのボタンを購入候補・すべてモードの44px
（候補登録フォームの高さ）に揃えたが、#1059（案B）で候補登録
フォームのラベルを横並びにし、全モードとも標準段33pxに統一
した。ここでは保有モードの行が他モードと同じ並び（flex・
gap 8px）で、ボタン高さの例外指定を持たないことを固定する。
描画での実測は tests_e2e/test_holding_button_size_1054.py と
tests_e2e/test_main_action_height_1059.py。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "web/app/static/app.css").read_text(encoding="utf-8")

HOLDINGS_ROW = (".action-row-10:has(> #holding-add-open)"
                ":not(:has(> #candidate-form))")


def _rule(selector):
    bodies = re.findall(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert bodies, selector
    return " ".join(bodies)


def test_holdings_row_matches_other_modes_without_height_exception():
    # 行はすべてモードと同じ flex（gap 8px）で並べ、ボタンは
    # 標準段33px（共通の button 規則）のまま。44pxの例外指定は
    # 持たない（#1059）。
    row = _rule(HOLDINGS_ROW)
    assert "display: flex" in row
    assert "gap: 8px" in row
    assert "height: 44px" not in CSS


def test_candidate_row_is_centered():
    # 購入候補・すべてモードの行はラベル横並びのフォームと
    # ボタンを中央でそろえる（#1059）。
    row = _rule(".action-row-10:has(> #candidate-form)")
    assert "align-items: center" in row
