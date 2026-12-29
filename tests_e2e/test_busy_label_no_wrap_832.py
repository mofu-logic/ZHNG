"""Issue #832: 処理中ラベルでボタン・行の高さが変わらないこと。

処理中表示の骨格 withBusy は全書き込み操作でラベルを「処理中…」に
差し替える。狭い行ボタン（↑など）ではラベルが折り返して行の高さが
伸び、画面がブレて見える（資産・費用の「＋」#828 と同型）。また
長いラベルのボタンは「処理中…」で縮み、隣の要素が寄る。
処理中でも高さが変わらず、幅が元の幅を下回らないことを実測する。
"""
import json
import time

from playwright.sync_api import expect


def _geometry(page, label):
    return page.evaluate(
        """(label) => {
          const btn = document.querySelector(
            '[aria-label="' + label + '"]');
          const row = btn.closest('tr');
          return {
            btnH: btn.getBoundingClientRect().height,
            btnW: btn.getBoundingClientRect().width,
            rowH: row.getBoundingClientRect().height,
            text: btn.textContent,
          };
        }""", label)


def test_move_button_busy_label_does_not_wrap(page, app_server):
    for name in ("A証券", "B証券"):
        r = page.request.post(
            app_server + "/api/v1/brokers",
            headers={"Content-Type": "application/json"},
            data=json.dumps({"name": name}))
        assert r.status == 201
    page.goto(app_server + "/settings")
    label = "B証券を上へ"
    expect(page.get_by_label(label)).to_be_visible()
    before = _geometry(page, label)

    def delay(route):
        if route.request.method == "POST":
            time.sleep(0.9)
        route.continue_()
    page.route("**/api/v1/brokers/*/move", delay)
    try:
        page.get_by_label(label).click(no_wait_after=True)
        page.wait_for_timeout(400)
        busy = _geometry(page, label)
    finally:
        page.unroute("**/api/v1/brokers/*/move", delay)
    assert busy["text"] == "処理中…", busy
    assert abs(busy["btnH"] - before["btnH"]) <= 1, (before, busy)
    assert abs(busy["rowH"] - before["rowH"]) <= 1, (before, busy)
    assert busy["btnW"] >= before["btnW"] - 1, (before, busy)
