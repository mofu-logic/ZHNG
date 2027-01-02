"""Issue #1054 保有モードの追加・インポートボタンの寸法統一。

保有モードには候補登録フォームが無く、追加・インポートボタン
だけが標準段33pxで、購入候補・すべてモードの44px（候補登録
フォームの高さ）より小さかった。保有モード側を変更して他モード
と同寸法にする。描画での実測は
tests_e2e/test_holding_button_size_1054.py。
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


def test_holdings_row_matches_candidate_form_height():
    # 行はすべてモードと同じ flex（gap 8px）で並べ、ボタン高さは
    # 候補登録フォームの高さ44pxに合わせる。
    row = _rule(HOLDINGS_ROW)
    assert "display: flex" in row
    assert "gap: 8px" in row
    buttons = _rule(HOLDINGS_ROW + " > button")
    assert "height: 44px" in buttons


def test_candidate_row_rule_unchanged():
    # 購入候補・すべてモードの見え方は変えない。
    row = _rule(".action-row-10:has(> #candidate-form)")
    assert "align-items: stretch" in row
