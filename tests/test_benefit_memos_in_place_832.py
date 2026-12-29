"""Issue #832: 優待メモの編集で再読み込みしない配線。

描画・操作の実測は tests_e2e/test_benefit_memos_in_place_832.py
が持ち、ここでは再読み込みの不在と、共通の部分差し替え
（refreshPageRegions）とアラート節の常設を固定する。
"""


def test_benefit_memo_edit_without_reload(client):
    html = client.get("/benefit-memos").text
    assert "location.reload" not in html
    assert 'id="benefit-deadline-alerts"' in html
    assert "refreshPageRegions" in html
