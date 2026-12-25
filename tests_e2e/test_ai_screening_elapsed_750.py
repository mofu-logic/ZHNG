"""AIスクリーニングの経過表示がポーリングで戻らないことのE2E（Issue #750）。

進捗ポーリング（2秒間隔）のたびに実行中セルが作り直され、経過表示が
初期値「経過 0:00」で描かれてから次の1秒tickで実経過へ直っていたため、
2秒ごとに0:00へ戻って見えた。実行APIを差し替えて「65秒前から実行中」の
状態を返し続け、ポーリングを2回以上またいでも経過表示が戻らない
（単調に増える）ことを実ブラウザで固定する。
"""

import json
import re
import time

from playwright.sync_api import expect


def _elapsed_seconds(text):
    m = re.fullmatch(r"経過 (?:(\d+):)?(\d+):(\d{2})", text.strip())
    assert m, text
    hours = int(m.group(1) or 0)
    return hours * 3600 + int(m.group(2)) * 60 + int(m.group(3))


def test_elapsed_clock_does_not_reset_on_poll(page, app_server):
    page.goto(app_server + "/ai-screening")
    first_row = page.locator("#ai-screening-tbody tr[data-code]").first
    code = first_row.get_attribute("data-code")
    assert code

    started_epoch_ms = int(time.time() * 1000) - 65_000
    run = {
        "id": "elapsed-test-run",
        "status": "running",
        "done_count": 0,
        "total_count": 1,
        "error": None,
        "items": [{
            "code": code,
            "status": "running",
            "score": None,
            "reason": None,
            "started_epoch_ms": started_epoch_ms,
        }],
    }
    polls = {"count": 0}

    def handle(route):
        if route.request.method == "GET":
            polls["count"] += 1
        route.fulfill(
            status=201 if route.request.method == "POST" else 200,
            content_type="application/json",
            body=json.dumps(run),
        )

    page.route("**/api/v1/ai-screening-runs**", handle)

    # 経過表示の変化をすべて記録する（セルが作り直されても拾えるよう
    # tbody 全体を監視する）。
    page.evaluate(
        """() => {
          window.__elapsedSeen = [];
          const record = () => {
            const clock = document.querySelector(
              '#ai-screening-tbody .elapsed-clock');
            if (clock) window.__elapsedSeen.push(clock.textContent);
          };
          new MutationObserver(record).observe(
            document.getElementById('ai-screening-tbody'),
            {childList: true, subtree: true, characterData: true});
        }"""
    )

    page.fill("#screening-request", "評価してください")
    # テスト用DBにはモデル接続が無いため実行ボタンが無効。実行APIは
    # 差し替え済みなので、ボタンだけ有効化して操作を通す。
    page.evaluate(
        "document.getElementById('screening-run').disabled = false")
    page.click("#screening-run")

    clock = page.locator("#ai-screening-tbody .elapsed-clock")
    expect(clock).to_be_visible()
    # ポーリング（開始0.5秒後→以後2秒間隔）を2回以上またぐまで待つ。
    deadline = time.time() + 15
    while polls["count"] < 2 and time.time() < deadline:
        page.wait_for_timeout(100)
    assert polls["count"] >= 2, "ポーリングが2回行われていない"
    page.wait_for_timeout(300)

    seen = page.evaluate("window.__elapsedSeen")
    seconds = [_elapsed_seconds(text) for text in seen]
    assert seconds, "経過表示が記録されていない"
    assert min(seconds) >= 65, seen
    assert seconds == sorted(seconds), seen
