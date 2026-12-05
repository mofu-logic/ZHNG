"""Issue #262 単位H: ログ画面のフィルタの部分更新（E2E）。

「絞り込む」ボタン押下でページ全体を再読み込みせず、
サーバ側（DB）で絞り込んだ直近200件の行で表部分だけを
差し替えることを実ブラウザで確認する。再読み込みが起きて
いないことは、window に置いた印が残ることで証明する。
"""
import psycopg
from playwright.sync_api import expect

ROWS = "#logs-tbody tr"


def _add_logs(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO app_logs(ts, severity, severity_number, body,"
            " attributes) VALUES (now(), 'INFO', 9, 'e2e.info_event',"
            " '{}'::jsonb), (now(), 'ERROR', 17, 'e2e.error_event',"
            " '{\"code\": \"9999\"}'::jsonb)"
        )
        conn.commit()


def test_logs_filter_without_reload(page, app_server, db_url):
    _add_logs(db_url)
    page.goto(app_server + "/logs")
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(1)
    page.evaluate("window.__noReloadMark = 42")

    page.locator("#logs-severity").select_option("ERROR")
    page.get_by_role("button", name="絞り込む").click()
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(0)
    assert page.evaluate("window.__noReloadMark") == 42

    page.locator("#logs-severity").select_option("")
    page.locator("#logs-q").fill("info_event")
    page.get_by_role("button", name="絞り込む").click()
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(0)
    assert page.evaluate("window.__noReloadMark") == 42
