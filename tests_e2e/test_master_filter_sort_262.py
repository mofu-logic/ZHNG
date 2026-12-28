"""Issue #262 単位E: 配当・優待マスタのサーバ側フィルタ・ソート（E2E）。

フィルタ変更・ソート・ソートクリアでページ全体を再読み込みせず、
サーバから返った行で表部分だけが差し替わることを実ブラウザで
確認する。件数表示はツールバー行の左端で「データ数：〇〇件」、
絞り込み結果に連動する。ソート状態は従来どおり表ごとに保存され、
再表示で復元される。部分更新で行が差し替わった後も、行の編集
ボタンが効く（イベント委譲）ことも確認する。

シード（tests_e2e/conftest.py）＋ test_master_filter_252 の追加行:
- 1111: 保有・配当40・優待あり・体感額5000
- 2222: 保有・配当30・優待 未設定・体感額0
- 3333: 保有・配当0・優待なし・体感額0
- 4444: 非保有・配当40・優待あり・体感額3000
"""
import time

import psycopg
from playwright.sync_api import expect

ROWS = "#master tbody tr"


def _add_master_rows(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " dividend_forecast) VALUES"
            " ('4444', CURRENT_DATE, 1500, 40)"
            " ON CONFLICT (code, snap_date) DO UPDATE SET"
            " dividend_forecast = EXCLUDED.dividend_forecast"
        )
        conn.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES ('3333', 'あり', 0), ('4444', 'あり', 3000)"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.execute(
            "UPDATE benefits SET benefit_status='あり'"
            " WHERE code='2222'"
        )
        conn.commit()


def _codes(page):
    cells = page.locator("#master tbody td.code")
    return [cells.nth(i).inner_text().split()[0]
            for i in range(cells.count())]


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
    expect(page.locator(".tbltoolbar .fcount")).to_contain_text(
        f"データ数：{n}件")


def _check(page, label):
    box = page.locator("label", has_text=label).locator(
        "input[type='checkbox']").first
    box.check()
    return box


def test_master_filter_without_reload(page, app_server, db_url):
    _add_master_rows(db_url)
    page.goto(app_server + "/master")
    expect(page.locator(ROWS)).to_have_count(4)
    _expect_count(page, 4)

    page.evaluate("window.__no_reload_marker = 42")
    url_before = page.url

    _check(page, "配当あり")
    _expect_codes(page, ["1111", "2222", "4444"])
    _expect_count(page, 3)
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42

    _check(page, "優待あり")
    # 母集団自体が優待「あり」のため件数は変わらない。
    _expect_codes(page, ["1111", "2222", "4444"])
    _expect_count(page, 3)

    _check(page, "保有中のみ")
    _expect_codes(page, ["1111", "2222"])
    _expect_count(page, 2)
    assert page.evaluate("window.__no_reload_marker") == 42

    # 全条件を外すと全件に戻る。
    for label in ("配当あり", "優待あり", "保有中のみ"):
        page.locator("label", has_text=label).locator(
            "input[type='checkbox']").first.uncheck()
    expect(page.locator(ROWS)).to_have_count(4)
    _expect_count(page, 4)


def test_master_sort_clear_and_restore(page, app_server, db_url):
    _add_master_rows(db_url)
    page.goto(app_server + "/master")
    _expect_codes(page, ["1111", "2222", "3333", "4444"])
    page.evaluate("window.__no_reload_marker = 7")

    header = page.locator("#master thead th", has_text="1株配当")
    header.click()  # 昇順: 0, 30, 40, 40（同値はコード昇順）
    _expect_codes(page, ["3333", "2222", "1111", "4444"])
    header.click()  # 降順: 40, 40, 30, 0
    _expect_codes(page, ["1111", "4444", "2222", "3333"])
    assert page.evaluate("window.__no_reload_marker") == 7

    # 保存されたソートは再表示（再読み込み）で復元される。
    page.reload()
    _expect_codes(page, ["1111", "4444", "2222", "3333"])

    # ソートをクリアすると初期順に戻り、保存も消える。
    page.locator(".tbltoolbar").get_by_role(
        "button", name="ソートをクリア", exact=True).click()
    _expect_codes(page, ["1111", "2222", "3333", "4444"])
    page.reload()
    _expect_codes(page, ["1111", "2222", "3333", "4444"])


def test_master_edit_button_works_after_filter(page, app_server, db_url):
    _add_master_rows(db_url)
    page.goto(app_server + "/master")
    _check(page, "配当あり")
    _expect_codes(page, ["1111", "2222", "4444"])
    row = page.locator("#master tbody tr").filter(has_text="4444")
    row.locator("button[data-edit-benefit]").click()
    expect(page.locator(".dlg-title")).to_contain_text("4444")
