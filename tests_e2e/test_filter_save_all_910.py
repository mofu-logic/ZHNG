"""Issue #910: 全フィルタ値保持（E2Eスモーク）。

未保存だった画面（注文と株式イベント・配当・優待マスタ・
優待メモ・動作ログ・部品見本）で、条件変更後に再読み込み
しても入力欄と絞り込み結果が復元され、「フィルタをクリア」
で保存も消えて初期状態に戻ることを実ブラウザで確認する。

シード（tests_e2e/conftest.py）: 保有3件（1111/2222/3333）、
買い注文3件（すべて約定済）、優待ありは1111のみ。
"""
from playwright.sync_api import expect


def test_orders_filter_saved_restored_and_cleared(page, app_server):
    page.goto(app_server + "/orders-and-stock-events")
    expect(page.locator("#buys tbody tr")).to_have_count(3)

    page.locator("#buys-status-filter").select_option("注文中")
    expect(page.locator("#buys tbody tr")).to_have_count(0)

    page.reload()
    expect(page.locator("#buys-status-filter")).to_have_value("注文中")
    expect(page.locator("#buys tbody tr")).to_have_count(0)

    page.locator("#buys-filter-clear").click()
    expect(page.locator("#buys tbody tr")).to_have_count(3)
    page.reload()
    expect(page.locator("#buys-status-filter")).to_have_value("")
    expect(page.locator("#buys tbody tr")).to_have_count(3)


def test_master_filter_saved_restored_and_cleared(page, app_server):
    page.goto(app_server + "/master")
    expect(page.locator("#master tbody tr")).to_have_count(1)

    page.locator("#mf-benefit-status").select_option("なし")
    expect(page.locator("#master tbody tr")).to_have_count(0)
    expect(page.locator("#mf-empty")).to_be_visible()

    page.reload()
    expect(page.locator("#mf-benefit-status")).to_have_value("なし")
    expect(page.locator("#master tbody tr")).to_have_count(0)

    page.locator("#mf-clear").click()
    expect(page.locator("#master tbody tr")).to_have_count(1)
    page.reload()
    expect(page.locator("#mf-benefit-status")).to_have_value("")
    expect(page.locator("#master tbody tr")).to_have_count(1)


def test_benefit_memos_filter_saved_restored_and_cleared(
        page, app_server):
    page.goto(app_server + "/benefit-memos")
    expect(page.locator("#benefit-memos tbody tr")).to_have_count(1)

    page.locator("#memo-waiting").check()
    expect(page.locator("#benefit-memos tbody tr")).to_have_count(0)

    page.reload()
    expect(page.locator("#memo-waiting")).to_be_checked()
    expect(page.locator("#benefit-memos tbody tr")).to_have_count(0)

    page.locator("#memo-filter-clear").click()
    expect(page.locator("#benefit-memos tbody tr")).to_have_count(1)
    page.reload()
    expect(page.locator("#memo-waiting")).not_to_be_checked()
    expect(page.locator("#benefit-memos tbody tr")).to_have_count(1)


def test_logs_filter_saved_restored_and_cleared(page, app_server):
    page.goto(app_server + "/logs")
    page.locator("#logs-severity").select_option("ERROR")
    page.locator("#logs-q").fill("no-such-event-910")
    page.locator("#logs-q").press("Enter")
    expect(page.locator("#logs-tbody")).to_contain_text(
        "ログがありません。")

    page.reload()
    expect(page.locator("#logs-severity")).to_have_value("ERROR")
    expect(page.locator("#logs-q")).to_have_value("no-such-event-910")
    expect(page.locator("#logs-tbody")).to_contain_text(
        "ログがありません。")

    page.locator("#logs-filter-clear").click()
    expect(page.locator("#logs-severity")).to_have_value("")
    expect(page.locator("#logs-q")).to_have_value("")
    page.reload()
    expect(page.locator("#logs-severity")).to_have_value("")
    expect(page.locator("#logs-q")).to_have_value("")


def test_catalog_filter_saved_restored_and_cleared(page, app_server):
    page.goto(app_server + "/component-catalog")
    expect(page.locator("#catalog-table tbody tr")).to_have_count(4)

    page.locator("#catalog-q").fill("トヨタ")
    page.locator("#catalog-q").press("Enter")
    expect(page.locator("#catalog-table tbody tr")).to_have_count(1)

    page.reload()
    expect(page.locator("#catalog-q")).to_have_value("トヨタ")
    expect(page.locator("#catalog-table tbody tr")).to_have_count(1)

    page.locator("#catalog-filter-clear").click()
    expect(page.locator("#catalog-table tbody tr")).to_have_count(4)
    page.reload()
    expect(page.locator("#catalog-q")).to_have_value("")
    expect(page.locator("#catalog-table tbody tr")).to_have_count(4)
