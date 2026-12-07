"""トースト部品の実描画（E2E）。

DESIGN.md 第6節「部品目録」のトースト定義と、部品見本ページの
見本ボタン（#catalog-show-toast）から、実ブラウザでの振る舞いを
固定する:

- 見本ボタンを押すと .toast が表示され、見本の文言が見える。
- 表示中のトーストは操作を妨げない（pointer-events: none で、
  表示中も他のボタンがクリックできる）。
- トーストは自動で消える（DOM から無くなる）。
- 見た目は新仕様: 背景 #595959・文字 #ffffff・枠線 1px solid
  #4d4d4d・影 0 4px 16px rgba(20,28,45,0.24)（computed style）。
- 表示時間は約1秒: フェード開始まで 1000ms で、旧仕様
  （2600ms+フェード）より早く DOM から無くなる。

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


def _assert_new_toast_style(toast):
    style = toast.evaluate(
        """el => { const s = getComputedStyle(el); return {
          backgroundColor: s.backgroundColor, color: s.color,
          borderTopWidth: s.borderTopWidth, borderTopStyle: s.borderTopStyle,
          borderTopColor: s.borderTopColor, boxShadow: s.boxShadow }; }"""
    )
    assert style["backgroundColor"] == "rgb(89, 89, 89)", style
    assert style["color"] == "rgb(255, 255, 255)", style
    assert style["borderTopWidth"] == "1px", style
    assert style["borderTopStyle"] == "solid", style
    assert style["borderTopColor"] == "rgb(77, 77, 77)", style
    assert "rgba(20, 28, 45, 0.24)" in style["boxShadow"], style
    assert "4px 16px" in style["boxShadow"], style


def test_toast_computed_style_matches_new_design(page, app_server):
    """トーストの computed style が新仕様の配色・枠線・影と一致する。"""
    toast = _open_catalog_and_show_toast(page, app_server)
    _assert_new_toast_style(toast)


def test_toast_fades_after_about_one_second(page, app_server):
    """フェード開始（opacity 0）が約1秒後で、旧 2600ms より早い。"""
    import time
    page.goto(app_server + "/component-catalog")
    start = time.monotonic()
    page.click("#catalog-show-toast")
    toast = page.locator(TOAST)
    expect(toast).to_be_visible()
    # opacity が 0 になる（フェードが始まる）まで待つ
    page.wait_for_function(
        "document.querySelector('.toast')"
        " && getComputedStyle(document.querySelector('.toast')).opacity === '0'",
        timeout=2200,
    )
    elapsed_ms = (time.monotonic() - start) * 1000
    assert elapsed_ms < 2200, f"フェード開始が遅すぎます: {elapsed_ms:.0f}ms"
    expect(page.locator(TOAST)).to_have_count(0, timeout=3000)
