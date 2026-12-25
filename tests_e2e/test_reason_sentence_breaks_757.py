"""理由ポップアップの句点改行（#757）の実ブラウザ確認。

実行中の動的更新（setReasonCell）で理由が入ったとき、ポップアップ
（data-tip／共有popover）だけ句点ごとに改行され、表のセルは
先頭20字＋「…」のままであることを固定する。実行APIは差し替えて
完了済みの理由を返し、実AIには接続しない。
"""
import json

from playwright.sync_api import expect

REASON = ("割安で配当も安定しています。財務も健全で、"
          "増配の余地があります。次も見ます。")
EXPECTED_TIP = ("割安で配当も安定しています。\n財務も健全で、"
                "増配の余地があります。\n次も見ます。")


def test_dynamic_reason_popup_breaks_at_periods(page, app_server):
    page.goto(app_server + "/ai-screening")
    first_row = page.locator("#ai-screening-tbody tr[data-code]").first
    code = first_row.get_attribute("data-code")
    assert code

    run = {
        "id": "sentence-breaks-test-run",
        "status": "succeeded",
        "done_count": 1,
        "total_count": 1,
        "error": None,
        "items": [{
            "code": code,
            "status": "succeeded",
            "score": 80,
            "reason": REASON,
            "started_epoch_ms": None,
        }],
    }

    def handle(route):
        route.fulfill(
            status=201 if route.request.method == "POST" else 200,
            content_type="application/json",
            body=json.dumps(run),
        )

    page.route("**/api/v1/ai-screening-runs**", handle)
    page.fill("#screening-request", "評価してください")
    # テスト用DBにはモデル接続が無いため実行ボタンが無効。実行APIは
    # 差し替え済みなので、ボタンだけ有効化して操作を通す。
    page.evaluate(
        "document.getElementById('screening-run').disabled = false")
    page.click("#screening-run")

    cell = page.locator(
        f'#ai-screening-tbody tr[data-code="{code}"] [data-reason]')
    span = cell.locator(".memo-tip-wide")
    expect(span).to_be_visible()
    # セルは先頭20字＋「…」のまま、ポップアップだけ改行される。
    assert span.inner_text() == REASON[:20] + "…"
    assert span.get_attribute("data-tip") == EXPECTED_TIP

    span.hover()
    popover = page.locator("#tooltip-popover")
    expect(popover).to_be_visible()
    assert popover.inner_text() == EXPECTED_TIP
    assert abs(popover.bounding_box()["width"] - 600) <= 1
