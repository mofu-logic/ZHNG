"""Issue #846: 資産画面の名前付き保存の操作スモークテスト。

名前をつけて保存→下書き編集→破棄確認→上書き保存→現在の資産と
の切り替え→下書きへの取り込み→削除まで、実ブラウザで通す。
"""
import psycopg
from playwright.sync_api import expect

from tests_e2e.helpers import dialog_cancel, dialog_ok, dialog_title


def _bank(page):
    return page.get_by_label("銀行預金の金額（円）")


def test_saved_asset_state_flow(page, app_server):
    page.goto(app_server + "/assets")
    select = page.locator("#saved-asset-select")
    expect(select.locator("option")).to_have_count(1)
    expect(page.locator("#saved-asset-overwrite")).to_be_disabled()
    expect(page.locator("#saved-asset-delete")).to_be_disabled()

    # 現在の資産へ金額を入れて即時保存し、名前をつけて保存する
    _bank(page).fill("2500000")
    _bank(page).blur()
    expect(page.locator("#asset-total")).to_have_text("2,500,000円")
    page.get_by_role("button", name="名前をつけて保存").click()
    dialog = page.locator("#saved-asset-save-as-dialog")
    expect(dialog).to_be_visible()
    page.locator("#saved-asset-save-as-name").fill("2026年末の想定")
    page.get_by_role("button", name="この名前で保存").click()
    expect(dialog).to_be_hidden()
    expect(select.locator("option:checked")).to_have_text(
        "2026年末の想定")
    expect(page.locator("#saved-asset-banner")).to_contain_text(
        "「2026年末の想定」を表示しています")
    expect(page.locator("#saved-asset-overwrite")).to_be_enabled()

    # 同じ名前では保存できず、理由がダイアログに残る
    page.get_by_role("button", name="名前をつけて保存").click()
    page.locator("#saved-asset-save-as-name").fill("2026年末の想定")
    page.get_by_role("button", name="この名前で保存").click()
    expect(page.locator("#saved-asset-save-as-error")).to_contain_text(
        "同じ名前では保存できません")
    page.locator("#saved-asset-save-as-cancel").click()
    expect(dialog).to_be_hidden()

    # 下書きで金額を変えると未保存になり、切り替えで破棄確認が出る
    _bank(page).fill("3000000")
    _bank(page).blur()
    expect(page.locator("#saved-asset-banner")).to_contain_text(
        "未保存の変更があります")
    expect(page.locator("#asset-total")).to_have_text("3,000,000円")
    select.select_option(label="現在の資産")
    expect(dialog_title(page)).to_have_text(
        "未保存の変更を破棄しますか？")
    dialog_cancel(page).click()
    expect(select.locator("option:checked")).to_have_text(
        "2026年末の想定")
    expect(_bank(page)).to_have_value("3000000")

    # 上書き保存で確定し、現在の資産は変わらない
    page.get_by_role("button", name="上書き保存").click()
    expect(page.locator("#saved-asset-banner")).not_to_contain_text(
        "未保存の変更があります")
    select.select_option(label="現在の資産")
    expect(_bank(page)).to_have_value("2500000")
    expect(page.locator("#asset-total-label")).to_have_text(
        "資産合計")
    select.select_option(label="2026年末の想定")
    expect(_bank(page)).to_have_value("3000000")
    expect(page.locator("#asset-total-label")).to_have_text(
        "資産合計（2026年末の想定）")
    expect(page.locator("#asset-total-diff")).to_contain_text(
        "現在の資産との差 +500,000円")

    # 保存済み表示中も取り込みは下書きへ有効で、破棄できる
    stock = page.get_by_label("株の金額（円）")
    expect(stock).to_have_value("0")
    page.get_by_role("button", name="保有評価額から取り込む").click()
    expect(stock).not_to_have_value("0")
    expect(page.locator("#saved-asset-banner")).to_contain_text(
        "未保存の変更があります")
    select.select_option(label="現在の資産")
    expect(dialog_title(page)).to_have_text(
        "未保存の変更を破棄しますか？")
    dialog_ok(page).click()
    expect(stock).to_have_value("0")
    select.select_option(label="2026年末の想定")
    expect(stock).to_have_value("0")
    expect(_bank(page)).to_have_value("3000000")

    # 削除は確認→結果ダイアログで、現在の資産表示へ戻る
    page.locator("#saved-asset-delete").click()
    expect(dialog_title(page)).to_have_text(
        "保存した資産を削除しますか？")
    dialog_ok(page).click()
    expect(dialog_title(page)).to_have_text("削除しました")
    dialog_ok(page).click()
    expect(select.locator("option")).to_have_count(1)
    expect(select.locator("option:checked")).to_have_text("現在の資産")
    expect(_bank(page)).to_have_value("2500000")


def test_saved_asset_state_without_dc(page, app_server, db_url):
    # Issue #850: 現在の資産に確定拠出年金が無い状態（移行済み等）
    # でも、名前をつけて保存と上書き保存が通る。
    page.goto(app_server + "/assets")
    expect(page.get_by_label("確定拠出年金の金額（円）")).to_be_visible()
    with psycopg.connect(db_url) as conn:
        conn.execute("DELETE FROM asset_items WHERE kind = 'dc'")
        conn.commit()
    page.reload()
    expect(page.get_by_label("確定拠出年金の金額（円）")).to_have_count(0)

    _bank(page).fill("2500000")
    _bank(page).blur()
    expect(page.locator("#asset-total")).to_have_text("2,500,000円")
    page.get_by_role("button", name="名前をつけて保存").click()
    dialog = page.locator("#saved-asset-save-as-dialog")
    expect(dialog).to_be_visible()
    page.locator("#saved-asset-save-as-name").fill("確定拠出年金なし")
    page.get_by_role("button", name="この名前で保存").click()
    expect(dialog).to_be_hidden()
    select = page.locator("#saved-asset-select")
    expect(select.locator("option:checked")).to_have_text(
        "確定拠出年金なし")
    expect(page.get_by_label("確定拠出年金の金額（円）")).to_have_count(0)

    # 読み込み後の下書き編集→上書き保存も通る
    _bank(page).fill("3000000")
    _bank(page).blur()
    expect(page.locator("#saved-asset-banner")).to_contain_text(
        "未保存の変更があります")
    page.get_by_role("button", name="上書き保存").click()
    expect(page.locator("#saved-asset-banner")).not_to_contain_text(
        "未保存の変更があります")
    select.select_option(label="現在の資産")
    expect(_bank(page)).to_have_value("2500000")
    select.select_option(label="確定拠出年金なし")
    expect(_bank(page)).to_have_value("3000000")
