"""AIスクリーニング直近1回の復元のE2E（Issue #769）。

保存済みの直近1回が、実ブラウザの再読み込み・別タブでも
点数・理由列と進捗文言に復元され、点数ソートが効くことを
固定する。実行して保存する経路は単体/APIテスト
（tests/test_ai_screening_latest_769.py）で固定する。画面から
実行すると文脈組み立てが外部取得（国債金利等）を試みるため、
E2Eでは実行せず保存済み結果を直接入れる（実ネットワークに
依存しないため）。
"""
import time

import psycopg
from playwright.sync_api import expect

SCORES = {"1111": 30, "2222": 90, "3333": 60}


def _codes(page):
    rows = page.locator("#ai-screening-tbody tr[data-code]")
    return [rows.nth(i).get_attribute("data-code")
            for i in range(rows.count())]


def _expect_codes(page, expected):
    page.wait_for_function(
        """expected => Array.from(document.querySelectorAll(
             '#ai-screening-tbody tr[data-code]'))
             .map(r => r.dataset.code).join(',') === expected""",
        arg=",".join(expected), timeout=10000)
    assert _codes(page) == expected


def test_latest_result_survives_reload_and_score_sort(
        page, app_server, db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO ai_connections"
            "(name, endpoint, api_key, model)"
            " VALUES (%s, %s, %s, %s)",
            ("テスト接続", "https://ai.example.test/v1",
             "test-only-key", "fake-model"))
        conn.execute(
            "INSERT INTO ai_screening_latest_run"
            "(id, run_id, status, error, started_epoch_ms)"
            " VALUES (1, %s, %s, NULL, %s)",
            ("e2e-latest-run", "succeeded",
             int(time.time() * 1000)))
        for position, (code, score) in enumerate(SCORES.items()):
            conn.execute(
                "INSERT INTO ai_screening_latest_items"
                "(code, position, status, score, reason)"
                " VALUES (%s, %s, %s, %s, %s)",
                (code, position, "succeeded", score,
                 f"{code} の評価理由です。尺度は100点満点です。"))
        conn.commit()

    page.goto(app_server + "/ai-screening")
    expect(page.locator("#screening-progress")).to_have_text(
        "3／3銘柄 完了（完了しました）")
    expect(page.locator(
        "tr[data-code='2222'] [data-score]")).to_have_text("90")
    expect(page.locator(
        "tr[data-code='2222'] [data-reason]")).to_contain_text(
            "2222 の評価理由")
    expect(page.locator("#screening-run")).to_be_enabled()
    expect(page.locator("#screening-stop")).to_be_hidden()

    # 再読み込みしても直近1回の点数・理由・進捗が残る
    page.reload()
    expect(page.locator("#screening-progress")).to_have_text(
        "3／3銘柄 完了（完了しました）")
    expect(page.locator(
        "tr[data-code='1111'] [data-score]")).to_have_text("30")

    # 点数ソート（昇順→降順）が復元後も効く
    header = page.locator(
        "#ai-screening-table thead th", has_text="点数")
    header.click()
    _expect_codes(page, ["1111", "3333", "2222"])
    header.click()
    _expect_codes(page, ["2222", "3333", "1111"])

    # 別タブ相当の新規ページでも直近1回が見える
    other = page.context.new_page()
    other.goto(app_server + "/ai-screening")
    expect(other.locator(
        "tr[data-code='3333'] [data-score]")).to_have_text("60")
