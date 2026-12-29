"""Issue #832: 資産の取り込みで再読み込みしない配線。

描画・操作の実測は tests_e2e/test_assets_import_in_place_832.py
が持ち、ここでは再読み込みの不在を固定する（資産画面の
再読み込みは取り込みだけが残っていた）。
"""


def test_assets_import_without_reload(client):
    html = client.get("/assets").text
    assert "location.reload" not in html
