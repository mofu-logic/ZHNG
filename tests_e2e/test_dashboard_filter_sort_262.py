"""Issue #262 単位D: 保有株一覧のサーバ側フィルタ・ソート（E2E）。

フィルタ変更・ソート・ソートクリアでページ全体を再読み込みせず、
サーバから返った行で表部分だけが差し替わることを実ブラウザで
確認する。件数表示はツールバー行の左端で「データ数：〇〇件」、
絞り込み結果に連動する。ソート状態は従来どおり表ごとに保存され、
再表示で復元される。

シード（tests_e2e/conftest.py）: 1111 テスト電気（特定・100株）／
2222 サンプル食品（特定・200株）／3333 モデル銀行（NISA・50株）。
"""
import time

from playwright.sync_api import expect

ROWS = "#holdings tbody tr"


def _codes(page):
    return [c.strip() for c in
            page.locator("#holdings tbody td.code").all_text_contents()]


def _expect_codes(page, expected, timeout=5.0):
    deadline = time.monotonic() + timeout
    actual = []
    while True:
        actual = _codes(page)
        if actual == expected:
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    assert actual == expected, f"行順: 期待={expected} 実際={actual}"


def _expect_count(page, n):
    expect(page.locator("#f-count")).to_contain_text(
        f"データ数：{n}件")


def test_dashboard_filter_without_reload(page, app_server):
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)
    _expect_count(page, 3)

    page.evaluate("window.__no_reload_marker = 42")
    url_before = page.url

    # 検索: テスト電気だけが残り、件数が連動する。
    page.locator("#f-q").fill("テスト")
    expect(page.locator(ROWS)).to_have_count(1)
    _expect_codes(page, ["1111"])
    _expect_count(page, 1)
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42

    # 検索を空に戻すと全件に戻る。
    page.locator("#f-q").fill("")
    expect(page.locator(ROWS)).to_have_count(3)
    _expect_count(page, 3)

    # 口座区分: NISA は 3333 だけ。
    page.locator("#f-account").select_option("NISA")
    expect(page.locator(ROWS)).to_have_count(1)
    _expect_codes(page, ["3333"])
    page.locator("#f-account").select_option("")
    expect(page.locator(ROWS)).to_have_count(3)

    # 合う行が無い条件では0件の注記が出て、件数は0件になる。
    page.locator("#f-q").fill("存在しない銘柄")
    expect(page.locator(ROWS)).to_have_count(0)
    _expect_count(page, 0)
    expect(page.locator("#hf-empty")).to_be_visible()
    assert page.evaluate("window.__no_reload_marker") == 42


def test_dashboard_sort_clear_and_restore(page, app_server):
    page.goto(app_server + "/")
    _expect_codes(page, ["1111", "2222", "3333"])
    page.evaluate("window.__no_reload_marker = 7")

    header = page.locator("#holdings thead th", has_text="株数")
    header.click()  # 昇順: 50, 100, 200
    _expect_codes(page, ["3333", "1111", "2222"])
    header.click()  # 降順: 200, 100, 50
    _expect_codes(page, ["2222", "1111", "3333"])
    assert page.evaluate("window.__no_reload_marker") == 7

    # 保存されたソートは再表示（再読み込み）で復元される。
    page.reload()
    _expect_codes(page, ["2222", "1111", "3333"])

    # ソートをクリアすると初期順に戻り、保存も消える。
    page.locator(".tbltoolbar:has(#f-count)").get_by_role(
        "button", name="ソートをクリア", exact=True).click()
    _expect_codes(page, ["1111", "2222", "3333"])
    page.reload()
    _expect_codes(page, ["1111", "2222", "3333"])
