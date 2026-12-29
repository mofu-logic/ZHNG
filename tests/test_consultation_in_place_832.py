"""Issue #832: AI相談ページで再読み込みしない配線。

描画・操作の実測は tests_e2e/test_consultation_in_place_832.py
が持ち、ここでは meta refresh と再読み込みの不在を固定する。
削除後の銘柄詳細への遷移は残る。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_consultation_template_without_reload():
    html = (ROOT / "web/app/templates/consultation.html").read_text(
        encoding="utf-8")
    assert "location.reload" not in html
    assert 'http-equiv="refresh"' not in html
    assert 'id="consultation-status"' in html
