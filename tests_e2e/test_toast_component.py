"""トースト部品の実描画（E2E）。

DESIGN.md 第6節「部品目録」のトースト定義と、部品見本ページの
見本ボタン（#catalog-show-toast）から、実ブラウザでの振る舞いを
固定する:

- 見本ボタンを押すと .toast が表示され、見本の文言が見える。
- 表示中のトーストは操作を妨げない（pointer-events: none で、
  表示中も他のボタンがクリックできる）。
- トーストは自動で消える（DOM から無くなる）。

見本の文言そのものは仕様で固定されていないため、テストは文言の
文字列ではなく「空でないテキストが見える」ことを固定する。
流儀は tests_e2e/test_component_catalog_271.py に合わせる。
"""

from pathlib import Path

from playwright.sync_api import expect

ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
TOAST = ".toast"


def _open_catalog_and_show_toast(page, app_server):
    page.goto(app_server + "/component-catalog")
    page.click("#catalog-show-toast")
    toast = page.locator(TOAST)
    expect(toast).to_be_visible()
    return toast


def test_catalog_toast_button_shows_toast(page, app_server):
    """見本ボタンでトーストが表示され、見本の文言が見える。"""
    toast = _open_catalog_and_show_toast(page, app_server)
    text = toast.inner_text().strip()
    assert text, "トーストに文言が表示されていません"

    # 描画確認用に、トースト表示中のスクリーンショットを残す。
    ARTIFACTS_DIR.mkdir(exist_ok=True)
    page.screenshot(path=str(ARTIFACTS_DIR / "toast-visible.png"))


def test_toast_does_not_block_other_controls(page, app_server):
    """表示中のトーストが下の要素の操作を妨げない。"""
    toast = _open_catalog_and_show_toast(page, app_server)

    pointer_events = toast.evaluate(
        "el => getComputedStyle(el).pointerEvents"
    )
    assert pointer_events == "none", (
        f"トーストの pointer-events が none ではありません: {pointer_events}"
    )

    # トースト表示中にも、ページ上の他のボタンが実際に
    # クリックできること（ダイアログ見本ボタンが開くこと）で確認する。
    page.click("#catalog-show-dialog")
    expect(
        page.locator("body > .dlg-overlay").last.locator(".dlg-title")
    ).to_have_text("ダイアログの見本")


def test_toast_disappears_automatically(page, app_server):
    """トーストは自動で消え、DOM から無くなる。"""
    _open_catalog_and_show_toast(page, app_server)
    expect(page.locator(TOAST)).to_have_count(0, timeout=15000)
