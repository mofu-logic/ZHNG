"""Issue #832: 注文と株式イベントの書き込みで再読み込みしない配線。

描画・操作の実測は tests_e2e/test_orders_in_place_832.py が持ち、
ここでは再読み込みの不在と空状態注記の常設を固定する。
"""


def test_orders_write_without_reload(client):
    html = client.get("/orders-and-stock-events").text
    assert "location.reload" not in html
    assert "location.replace" not in html
    assert 'id="buys-none-note"' in html
    assert 'id="sales-none-note"' in html
    assert 'id="stock-events-none-note"' in html
