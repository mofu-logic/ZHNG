"""Issue #832: サマリーのニュース完了で再読み込みしない配線。

描画・操作の実測は tests_e2e/test_summary_in_place_832.py が
持ち、ここでは再読み込みの不在と結果節の常設を固定する。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_summary_template_without_reload():
    html = (ROOT / "web/app/templates/summary.html").read_text(
        encoding="utf-8")
    assert "location.reload" not in html
    assert 'id="ir-check-results"' in html
