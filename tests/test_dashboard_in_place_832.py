"""Issue #832: 保有銘柄一覧の書き込みで再読み込みしない配線。

描画・操作の実測は tests_e2e/test_dashboard_in_place_832.py が
持ち、ここでは再読み込みの不在と空状態注記の常設を固定する。
KPIカードはサマリーへ移したため銘柄一覧には無い（#1021）。
"""


def test_dashboard_write_without_reload(client):
    html = client.get("/").text
    assert "location.reload" not in html
    assert 'id="holdings-kpis"' not in html
    assert "kpis-configured" not in html
    assert 'id="holdings-none-note"' in html
    assert 'id="trust-none-note"' in html
