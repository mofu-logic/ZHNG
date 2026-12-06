"""Issue #262 単位H＋Issue #287 PR-2: ログ画面のフィルタ（E2E）。

サーバ側（DB）で絞り込んだ直近200件の行で表部分だけを
差し替えることを実ブラウザで確認する。

Issue #287 PR-2: フィルタを DESIGN.md のフィルタの型に統一する。
「絞り込む」ボタンは無く、レベル選択（#logs-severity）の変更と
検索入力（#logs-q）の変更（change、またはデバウンス付き input）
だけで差し替わる。ボタンのクリックは使わない。
再読み込みが起きていないことは、window に置いた印が残ることで
証明する。

発火方式が change の実装でも通るよう、検索入力は入力後に Tab で
入力欄を離れる（change の確定）ところまでを「入力」とする。
デバウンス付き input の実装では Tab の前に既に発火している。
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
    expect(page.get_by_role("button", name="絞り込む")).to_have_count(0)
    page.evaluate("window.__noReloadMark = 42")

    # レベル選択だけで（ボタンを押さずに）差し替わる。
    page.locator("#logs-severity").select_option("ERROR")
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(0)
    assert page.evaluate("window.__noReloadMark") == 42

    # レベルを戻すと全件に戻り、検索入力だけでも差し替わる。
    page.locator("#logs-severity").select_option("")
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(1)

    page.locator("#logs-q").press_sequentially("info_event")
    page.keyboard.press("Tab")
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(0)
    assert page.evaluate("window.__noReloadMark") == 42

    # 検索入力を消すと全件に戻ることも、同じく入力だけで差し替わる。
    page.locator("#logs-q").fill("")
    page.keyboard.press("Tab")
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(1)
    assert page.evaluate("window.__noReloadMark") == 42


def test_logs_filter_enter_does_not_reload(page, app_server, db_url):
    """検索入力で Enter を押してもページ全体は再読み込みされない。

    Issue #287 PR-2: Enter キー等でページ全体が再読み込みされる
    形を残さない。入力で絞り込まれた後に Enter を押しても、
    window の印と絞り込み結果がそのまま残ることで確認する。
    """
    _add_logs(db_url)
    page.goto(app_server + "/logs")
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(1)
    page.locator("#logs-q").press_sequentially("info_event")
    page.keyboard.press("Tab")
    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(0)

    page.evaluate("window.__noReloadMark = 42")
    url_before = page.url
    page.locator("#logs-q").press("Enter")

    expect(page.locator(ROWS, has_text="e2e.info_event")).to_have_count(1)
    expect(page.locator(ROWS, has_text="e2e.error_event")).to_have_count(0)
    assert page.url == url_before
    assert page.evaluate("window.__noReloadMark") == 42
