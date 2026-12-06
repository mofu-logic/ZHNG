"""Issue #262 単位F: 購入候補のサーバ側ソート（E2E）。

ソート・ソートクリアでページ全体を再読み込みせず、サーバから
返った行で表部分だけが差し替わることを実ブラウザで確認する。
件数表示はツールバー行の左端で標準文言「データ数：〇〇件」。
ソート状態は従来どおり表ごとに保存され、再表示で復元される。
部分更新で行が差し替わった後も、行の編集ボタンが効く
（イベント委譲）ことも確認する。購入候補にはフィルタは無い。

シード（tests_e2e/conftest.py）＋本ファイルの追加行:
- 1111: テスト電気、現在値 1000（価格ポイント）
- 2222: サンプル食品、現在値 1600（価格ポイント）
- 3333: モデル銀行、現在値 2100（価格ポイント）
"""
import time

import psycopg
from playwright.sync_api import expect

ROWS = "#candidates tbody tr"


def _add_candidates(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code) VALUES"
            " ('1111'), ('2222'), ('3333')"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.commit()


def _codes(page):
    cells = page.locator("#candidates tbody td.code")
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


def test_candidates_sort_without_reload(page, app_server, db_url):
    _add_candidates(db_url)
    page.goto(app_server + "/candidates")
    expect(page.locator(ROWS)).to_have_count(3)
    _expect_count(page, 3)
    _expect_codes(page, ["1111", "2222", "3333"])

    page.evaluate("window.__no_reload_marker = 42")
    url_before = page.url

    header = page.locator("#candidates thead th", has_text="現在値")
    header.click()  # 昇順: 1000, 1600, 2100
    _expect_codes(page, ["1111", "2222", "3333"])
    header.click()  # 降順: 2100, 1600, 1000
    _expect_codes(page, ["3333", "2222", "1111"])
    _expect_count(page, 3)
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42

    # 名前順（文字列列）もサーバ側で差し替わる。
    name_header = page.locator("#candidates thead th", has_text="銘柄名")
    name_header.click()  # 昇順: サンプル食品 < テスト電気 < モデル銀行
    _expect_codes(page, ["2222", "1111", "3333"])
    assert page.evaluate("window.__no_reload_marker") == 42


def test_candidates_sort_clear_and_restore(page, app_server, db_url):
    _add_candidates(db_url)
    page.goto(app_server + "/candidates")
    _expect_codes(page, ["1111", "2222", "3333"])
    page.evaluate("window.__no_reload_marker = 7")

    header = page.locator("#candidates thead th", has_text="現在値")
    header.click()
    header.click()  # 降順
    _expect_codes(page, ["3333", "2222", "1111"])
    assert page.evaluate("window.__no_reload_marker") == 7

    # 保存されたソートは再表示（再読み込み）で復元される。
    page.reload()
    _expect_codes(page, ["3333", "2222", "1111"])

    # ソートをクリアすると初期順（登録順）に戻り、保存も消える。
    page.locator(".tbltoolbar").get_by_role(
        "button", name="ソートをクリア", exact=True).click()
    _expect_codes(page, ["1111", "2222", "3333"])
    page.reload()
    _expect_codes(page, ["1111", "2222", "3333"])


def test_candidates_edit_button_works_after_sort(page, app_server, db_url):
    _add_candidates(db_url)
    page.goto(app_server + "/candidates")
    header = page.locator("#candidates thead th", has_text="現在値")
    header.click()
    header.click()  # 降順で先頭が 3333 になる
    _expect_codes(page, ["3333", "2222", "1111"])
    row = page.locator("#candidates tbody tr").filter(has_text="3333")
    row.locator("button[data-edit-candidate]").click()
    expect(page.locator(".dlg-title")).to_contain_text("3333")
