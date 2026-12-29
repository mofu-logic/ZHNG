"""Issue #832: 配当・優待マスタの追加・編集で再読み込みしない配線。

描画・操作の実測は tests_e2e/test_master_in_place_832.py が持ち、
ここでは再読み込みの不在と空状態注記の常設を固定する。
"""


def test_master_write_without_reload(client):
    html = client.get("/master").text
    assert "location.reload" not in html
    assert 'id="mf-none-note"' in html
