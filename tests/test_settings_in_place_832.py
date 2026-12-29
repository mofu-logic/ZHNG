"""Issue #832: 設定画面の書き込みで再読み込みしない配線。

描画・操作の実測は tests_e2e/test_settings_in_place_832.py が
持ち、ここでは再読み込みの不在と節の常設を固定する。
"""


def test_settings_write_without_reload(client):
    html = client.get("/settings?tab=general").text
    assert "location.reload" not in html
    assert 'id="brokers-section"' in html
    html = client.get("/settings?tab=ai").text
    assert "location.reload" not in html
    assert 'id="ai-connections-section"' in html
    assert 'id="ai-skills-section"' in html
    assert 'id="ai-request-templates-section"' in html
