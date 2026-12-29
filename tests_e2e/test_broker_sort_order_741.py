"""証券会社の並び替え操作スモークテスト（Issue #741）。

設定画面で↑↓を実際に押し、保存されて再表示後も並びが保たれること、
先頭の↑・末尾の↓が押せないことを実ブラウザで固定する。
シードの「テスト証券」が先頭にあり、追加分は末尾に付く。
"""

import json

from playwright.sync_api import expect


def _row_names(page):
    return page.locator("#brokers tbody tr td:first-child").all_inner_texts()


def test_broker_reorder_up_down(page, app_server):
    for name in ("A証券", "B証券", "C証券"):
        r = page.request.post(
            app_server + "/api/v1/brokers",
            headers={"Content-Type": "application/json"},
            data=json.dumps({"name": name}))
        assert r.status == 201
    page.goto(app_server + "/settings")
    expect(page.locator("#brokers tbody tr")).to_have_count(4)
    expect(page.locator("#brokers tbody tr td:first-child")).to_have_text(["テスト証券", "A証券", "B証券", "C証券"])
    # 操作列のボタンは右端に寄り、名称変更／削除／↑／↓の順に並ぶ
    buttons = page.locator("#brokers tbody tr").first.locator("button")
    boxes = [buttons.nth(i).bounding_box() for i in range(4)]
    assert [b["x"] for b in boxes] == sorted(b["x"] for b in boxes)
    table_box = page.locator("#brokers").bounding_box()
    right_gap = (table_box["x"] + table_box["width"]) - (
        boxes[-1]["x"] + boxes[-1]["width"])
    assert 0 <= right_gap <= 8, right_gap
    expect(page.get_by_label("テスト証券を上へ")).to_be_disabled()
    expect(page.get_by_label("C証券を下へ")).to_be_disabled()

    with page.expect_response(
            lambda r: "/move" in r.url and r.request.method == "POST"):
        page.get_by_label("C証券を上へ").click()
    expect(page.locator("#brokers tbody tr")).to_have_count(4)
    expect(page.locator("#brokers tbody tr td:first-child")).to_have_text(["テスト証券", "A証券", "C証券", "B証券"])

    page.reload()
    expect(page.locator("#brokers tbody tr")).to_have_count(4)
    expect(page.locator("#brokers tbody tr td:first-child")).to_have_text(["テスト証券", "A証券", "C証券", "B証券"])
    expect(page.get_by_label("B証券を下へ")).to_be_disabled()
