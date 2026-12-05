"""Issue #271: 部品見本ページ（/component-catalog）の実描画（E2E）。

本番確認で見つかった不具合の再現テスト。見本ページのスクリプトが
共通スクリプト（base.html）の定義より前に実行され、
``buildPolicyChecks is not defined`` の pageerror でスクリプト
ブロック全体が止まると、方針チェックボックスが描画されず、
後段で登録するダイアログ見本・表の部分更新の配線も効かなくなる。
静的な HTML の文字列だけでは検出できないため、実ブラウザで
描画と操作の結果を固定する。
"""

from playwright.sync_api import expect

from helpers import dialog_message, dialog_ok, dialog_title

POLICY_CHECKS = "#catalog-policy-checks input[type='checkbox']"
CATALOG_ROWS = "#catalog-tbody tr"


def _open_catalog(page, app_server, errors):
    """コンソール／ページエラーを集めながら見本ページを開く。"""
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on(
        "console",
        lambda msg: errors.append(msg.text) if msg.type == "error" else None,
    )
    page.goto(app_server + "/component-catalog")
    return errors


def test_catalog_no_console_or_page_errors(page, app_server):
    """ページ読み込みでコンソール／ページエラーが出ない。"""
    errors = _open_catalog(page, app_server, [])
    expect(page.locator("h2")).to_have_text("部品見本")
    assert errors == [], f"ページ読み込みでエラーが出ました: {errors}"


def test_catalog_policy_checks_rendered(page, app_server):
    """方針チェックボックス（値上がり／配当／優待）が描画される。

    見本の初期方針は「配当・優待」なので、配当と優待だけが
    チェック済みになる（buildPolicyChecks の引数どおり）。
    """
    page.goto(app_server + "/component-catalog")
    checks = page.locator(POLICY_CHECKS)
    expect(checks).to_have_count(3)
    values = checks.evaluate_all("els => els.map(el => el.value)")
    assert values == ["値上がり", "配当", "優待"]
    checked = checks.evaluate_all("els => els.map(el => el.checked)")
    assert checked == [False, True, True]


def test_catalog_show_dialog_opens(page, app_server):
    """ダイアログ見本ボタンで showDialog のダイアログが実際に開く。"""
    page.goto(app_server + "/component-catalog")
    page.click("#catalog-show-dialog")
    expect(dialog_title(page)).to_have_text("ダイアログの見本")
    expect(dialog_message(page)).to_have_text(
        "showDialog の見本です。実データには触れていません。"
    )
    dialog_ok(page).click()


def test_catalog_table_filter_partial_update(page, app_server):
    """表の見本: 検索入力だけで行が再読み込みなしに部分更新される。

    Issue #287 PR-1: フィルタを DESIGN.md のフィルタの型に統一する。
    「絞り込む」ボタンは無く、#catalog-q の変更（change、または
    デバウンス付き input）で /component-catalog/rows を取得して
    行と件数表示をその場で差し替える。ボタンのクリックは使わない。

    発火方式が change の実装でも通るよう、入力後に Tab で入力欄を
    離れる（change の確定）ところまでを「入力」とする。デバウンス
    付き input の実装では Tab の前に既に発火している。
    再読み込みが起きていないことは、window に置いた印が
    残ることで証明する（test_logs_filter_262 と同じ方式）。
    """
    page.goto(app_server + "/component-catalog")
    expect(page.locator(CATALOG_ROWS)).to_have_count(4)
    expect(
        page.get_by_role("button", name="絞り込む")
    ).to_have_count(0)
    page.evaluate("window.__noReloadMark = 42")

    page.locator("#catalog-q").press_sequentially("トヨタ")
    page.keyboard.press("Tab")

    expect(page.locator(CATALOG_ROWS)).to_have_count(1)
    expect(page.locator(CATALOG_ROWS, has_text="トヨタ自動車")).to_have_count(1)
    expect(page.locator("#catalog-count")).to_have_text("データ数：1件")
    assert page.evaluate("window.__noReloadMark") == 42

    # 入力を消すと全件に戻ることも、同じく入力だけで差し替わる。
    page.locator("#catalog-q").fill("")
    page.keyboard.press("Tab")
    expect(page.locator(CATALOG_ROWS)).to_have_count(4)
    expect(page.locator("#catalog-count")).to_have_text("データ数：4件")
    assert page.evaluate("window.__noReloadMark") == 42


def test_catalog_filter_enter_does_not_reload(page, app_server):
    """検索入力で Enter を押してもページ全体は再読み込みされない。

    Issue #287 PR-1: Enter キー等でページ全体が再読み込みされる
    形を残さない。入力で絞り込まれた後に Enter を押しても、
    window の印と絞り込み結果がそのまま残ることで確認する。
    """
    page.goto(app_server + "/component-catalog")
    expect(page.locator(CATALOG_ROWS)).to_have_count(4)
    page.locator("#catalog-q").press_sequentially("トヨタ")
    page.keyboard.press("Tab")
    expect(page.locator(CATALOG_ROWS)).to_have_count(1)

    page.evaluate("window.__noReloadMark = 42")
    url_before = page.url
    page.locator("#catalog-q").press("Enter")

    expect(page.locator(CATALOG_ROWS)).to_have_count(1)
    expect(page.locator("#catalog-count")).to_have_text("データ数：1件")
    assert page.url == url_before
    assert page.evaluate("window.__noReloadMark") == 42
