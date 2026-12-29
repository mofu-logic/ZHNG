"""Issue #832: 購入候補の登録・編集・削除で再読み込みしない配線。

描画・操作の実測は tests_e2e/test_candidates_in_place_832.py が
持ち、ここでは再読み込みの不在と空状態注記の常設を固定する。
"""


def test_candidates_write_without_reload(client):
    html = client.get("/candidates").text
    assert "location.reload" not in html
    assert 'id="cand-empty-note"' in html
