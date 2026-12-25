"""Issue #760: フィルタ条件の保存・復元・クリア（E2Eスモーク）。

「フィルタをクリア」がある画面（保有銘柄一覧・AIスクリーニング）
で、条件変更後に再読み込みしても入力欄と絞り込み結果が復元され、
「フィルタをクリア」で保存も消えて初期状態に戻ることを実ブラウザ
で確認する。

シード（tests_e2e/conftest.py）: 1111 テスト電気／2222 サンプル
食品／3333 モデル銀行（保有3件）。
"""
from playwright.sync_api import expect

ROWS = "#holdings tbody tr"


def test_dashboard_filter_saved_restored_and_cleared(page, app_server):
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)

    page.locator("#f-q").fill("テスト")
    expect(page.locator(ROWS)).to_have_count(1)

    # 再読み込みで検索文字列と絞り込み結果が復元される。
    page.reload()
    expect(page.locator("#f-q")).to_have_value("テスト")
    expect(page.locator(ROWS)).to_have_count(1)

    # 画面遷移して戻っても復元される。
    page.goto(app_server + "/candidates")
    page.goto(app_server + "/")
    expect(page.locator("#f-q")).to_have_value("テスト")
    expect(page.locator(ROWS)).to_have_count(1)

    # クリアで保存も消え、再読み込み後も初期状態。
    page.locator("#f-clear").click()
    expect(page.locator(ROWS)).to_have_count(3)
    page.reload()
    expect(page.locator("#f-q")).to_have_value("")
    expect(page.locator(ROWS)).to_have_count(3)


def test_ai_screening_filter_saved_and_cleared(page, app_server):
    page.goto(app_server + "/ai-screening")
    expect(page.locator("#ai-screening-table tbody tr")).to_have_count(3)

    page.locator("#sf-price-min").fill("999999")
    expect(page.locator("#ai-screening-table tbody tr")).to_have_count(0)

    page.reload()
    expect(page.locator("#sf-price-min")).to_have_value("999999")
    expect(page.locator("#ai-screening-table tbody tr")).to_have_count(0)

    page.locator("#sf-clear").click()
    expect(page.locator("#ai-screening-table tbody tr")).to_have_count(3)
    page.reload()
    expect(page.locator("#sf-price-min")).to_have_value("")
    expect(page.locator("#ai-screening-table tbody tr")).to_have_count(3)
