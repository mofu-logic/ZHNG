"""Issue #913: 約定状態タグの色分け（E2Eスモーク）。

モック案A（バッジ形）: 注文中＝黄系・一部約定＝青系・
約定済＝緑系・取消済み＝灰色。注文を追加して色を確認し、
取消して灰色タグが付くところまで実ブラウザで通す。

シード（tests_e2e/conftest.py）: 買い注文3件（すべて約定済）、
売り注文0件、4444 ノート工業（保有なし・追加対象）、
証券会社「テスト証券」。
"""
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_message, dialog_ok

# DESIGN.md の背景トークン値（status-*-bg / surface-hover）
PENDING_BG = "rgb(253, 240, 211)"    # #fdf0d3
PARTIAL_BG = "rgb(227, 236, 247)"    # #e3ecf7
EXECUTED_BG = "rgb(226, 240, 231)"   # #e2f0e7
CANCELLED_BG = "rgb(238, 241, 246)"  # #eef1f6


def _bg(tag):
    return tag.evaluate("el => getComputedStyle(el).backgroundColor")


def test_order_status_tags_are_color_coded(page, app_server):
    page.goto(app_server + "/orders-and-stock-events")
    expect(page.locator("#buys tbody tr")).to_have_count(3)

    # シードの約定済は緑系タグで、文字も併記される。
    executed = page.locator("#buys .tag.status-executed")
    expect(executed).to_have_count(3)
    expect(executed.first).to_have_text("約定済")
    assert _bg(executed.first) == EXECUTED_BG

    # 「注文中」の買い注文を追加すると黄系タグで表示される。
    page.click("#buy-add-open")
    form = page.locator("#buy-form")
    form.locator("input[name='code']").fill("4444")
    form.locator("select[name='account_type']").select_option("特定")
    form.locator("select[name='broker']").select_option("テスト証券")
    form.locator("input[name='avg_price']").fill("1800")
    form.locator("input[name='shares']").fill("30")
    form.locator("input[name='order_start_date']").fill("2026-03-31")
    form.locator("button[type='submit']").click()
    expect(dialog_message(page)).to_have_text(
        "4444 ノート工業 の買い注文を追加しました。")
    dialog_ok(page).click()

    row = page.locator("#buys tbody tr").filter(has_text="4444")
    pending = row.locator(".tag.status-pending")
    expect(pending).to_have_text("注文中")
    assert _bg(pending) == PENDING_BG

    # 取り消すと灰色の「取消済み」タグが併記される。
    row.locator("button[data-cancel]").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    cancelled = row.locator(".tag.status-cancelled")
    expect(cancelled).to_have_text("取消済み")
    assert _bg(cancelled) == CANCELLED_BG

    # 「一部約定」の買い注文は青系タグで表示される。
    page.click("#buy-add-open")
    form = page.locator("#buy-form")
    form.locator("input[name='code']").fill("4444")
    form.locator("select[name='account_type']").select_option("特定")
    form.locator("select[name='broker']").select_option("テスト証券")
    form.locator("input[name='avg_price']").fill("1800")
    form.locator("input[name='shares']").fill("30")
    form.locator("select[name='status']").select_option("一部約定")
    form.locator("input[name='executed_shares']").fill("10")
    form.locator("input[name='order_start_date']").fill("2026-04-01")
    form.locator("button[type='submit']").click()
    expect(dialog_message(page)).to_have_text(
        "4444 ノート工業 の買い注文を追加しました。")
    dialog_ok(page).click()

    partial = page.locator("#buys .tag.status-partial")
    expect(partial).to_have_text("一部約定")
    assert _bg(partial) == PARTIAL_BG
