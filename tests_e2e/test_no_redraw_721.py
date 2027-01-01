"""Issue #721: 表示後の再描画が無いことの E2E。

- 保存済みソート（Cookie）は初期描画に反映され、表示後に行を
  取り直す通信（/stocks/candidates/rows）が起きない。
- 保有銘柄一覧で重複宣言のコンソールエラーが出ず、保有銘柄の
  追加・インポート、投資信託のインポートのダイアログが開く。
- AIスクリーニング表示直後のレイアウトシフトが無い。
- メニュー遷移で View Transition が発火する（pagereveal の
  viewTransition 有無を数える）。
"""
import psycopg
from playwright.sync_api import expect


def _add_candidates(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code) VALUES"
            " ('1111'), ('2222'), ('3333')"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.commit()


def _codes(page, table):
    cells = page.locator(f"#{table} tbody td.code")
    return [cells.nth(i).inner_text().split()[0]
            for i in range(cells.count())]


def test_saved_sort_renders_initially_without_refetch(
        page, app_server, db_url):
    _add_candidates(db_url)
    page.goto(app_server + "/stocks/candidates")
    header = page.locator("#candidates thead th", has_text="現在値")
    header.click()  # 昇順
    header.click()  # 降順（保存される）
    expect(page.locator("#candidates tbody tr")).to_have_count(3)
    page.wait_for_timeout(300)
    assert _codes(page, "candidates") == ["3333", "2222", "1111"]

    rows_requests = []
    page.on("request", lambda r: rows_requests.append(r.url)
            if "/stocks/candidates/rows" in r.url else None)
    page.goto(app_server + "/summary")
    page.goto(app_server + "/stocks/candidates")
    page.wait_for_timeout(800)
    assert _codes(page, "candidates") == ["3333", "2222", "1111"]
    assert rows_requests == [], rows_requests
    expect(page.locator(
        "#candidates thead th", has_text="現在値")).to_contain_text("▼")


def test_dashboard_no_console_error_and_dialogs_open(page, app_server):
    errors = []
    page.on("console", lambda m: errors.append(m.text)
            if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(app_server + "/")
    page.wait_for_timeout(500)
    assert errors == [], errors
    for open_id, dialog_id in (
            ("holding-add-open", "holding-add-dialog"),
            ("holding-import-open", "holding-import-dialog"),
            ("trust-import-open", "trust-import-dialog")):
        page.locator(f"#{open_id}").click()
        expect(page.locator(f"#{dialog_id}")).to_be_visible()
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)


def test_ai_screening_no_layout_shift(page, app_server, db_url):
    _add_candidates(db_url)
    page.add_init_script("""
      window.__cls = 0;
      new PerformanceObserver((list) => {
        for (const e of list.getEntries()) {
          if (!e.hadRecentInput) window.__cls += e.value;
        }
      }).observe({type: 'layout-shift', buffered: true});
    """)
    page.goto(app_server + "/ai-screening")
    page.wait_for_timeout(1200)
    assert page.evaluate("window.__cls") < 0.01


def test_menu_navigation_fires_view_transition(page, app_server):
    page.add_init_script("""
      window.addEventListener('pagereveal', (e) => {
        const n = Number(localStorage.getItem('vt-count') || 0);
        const fired = Number(localStorage.getItem('vt-fired') || 0);
        localStorage.setItem('vt-count', String(n + 1));
        if (e.viewTransition) {
          localStorage.setItem('vt-fired', String(fired + 1));
        }
      });
    """)
    page.goto(app_server + "/summary")
    page.evaluate("localStorage.setItem('vt-count', '0');"
                  "localStorage.setItem('vt-fired', '0')")
    for href in ("/stocks/holdings", "/benefit-memos", "/summary",
                 "/stocks/holdings", "/benefit-memos", "/summary"):
        page.locator(f"#sidebar a[href='{href}']").click()
        page.wait_for_load_state("load")
        page.wait_for_timeout(450)
    count = page.evaluate("Number(localStorage.getItem('vt-count'))")
    fired = page.evaluate("Number(localStorage.getItem('vt-fired'))")
    assert count >= 6, count
    assert fired == count, (fired, count)
