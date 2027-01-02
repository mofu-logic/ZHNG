"""Issue #1059 主アクション33px統一とラジオボタン18px。

利用者原文:「A案はちょっと大きいね、銘柄コードと入力を2行に
したのが良くない感じ。C案は元のサイズと変わらない感じがする。
B案で行きたい」

候補登録フォームのラベルを横並びにして主アクション行全体を
標準段33px（spacing.control-height）に収め、44px例外を消す
（#1056は例外自体が無くなるため閉じる）。ラジオボタンは
チェックボックスと共通寸法18px（spacing.choice-size、#1058で
定義）にし、フィルタ内は16pxのまま。描画での実測は
tests_e2e/test_candidate_register_row_1040.py と
tests_e2e/test_holding_button_size_1054.py。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "web/app/static/app.css").read_text(encoding="utf-8")
SCREEN = (ROOT / "docs/screens/stock-list.md").read_text(
    encoding="utf-8")


def _rule(selector):
    bodies = re.findall(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert bodies, selector
    return " ".join(bodies)


def test_no_44px_height_exception():
    # スイッチの幅44pxは型の定義どおり残る。高さの例外だけ消す。
    assert "height: 44px" not in CSS
    assert "フォームの高さ" not in SCREEN
    assert "ラベル上置き" not in SCREEN


def test_candidate_form_label_is_inline():
    label = _rule("#candidate-form label")
    assert "flex-direction: row" in label
    assert "align-items: center" in label


def test_main_action_row_is_centered_not_stretched():
    row = _rule(".action-row-10:has(> #candidate-form)")
    assert "align-items: center" in row
    assert "align-self: stretch" not in CSS


def test_radio_matches_checkbox_size():
    radio = _rule('input[type="radio"]')
    assert "width: 18px" in radio
    assert "height: 18px" in radio
    # フィルタ内は16pxのまま（詳細度の高いフィルタ側の規則が勝つ）。
    filt = _rule('.filters input[type="checkbox"]:not(.switch), '
                 '.filters input[type="radio"]')
    assert "width: 16px" in filt
    assert "height: 16px" in filt
