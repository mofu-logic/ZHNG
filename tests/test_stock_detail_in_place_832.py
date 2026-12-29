"""Issue #832: 銘柄詳細の訂正・実績合わせで再読み込みしない配線。

描画・操作の実測は tests_e2e/test_stock_detail_in_place_832.py
が持ち、ここでは再読み込みの不在と節の常設を固定する。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_stock_detail_template_without_reload():
    html = (ROOT / "web/app/templates/stock_detail.html").read_text(
        encoding="utf-8")
    assert "location.reload" not in html
    for section_id in (
            "stock-holdings-section", "stock-judgment-section",
            "stock-benefit-section", "stock-history-section",
            "stock-operations-section"):
        assert f'id="{section_id}"' in html
