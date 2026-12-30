"""CSVインポートのカラム設定の名前付き保存の操作スモーク（#914）。

株式・投資信託の両方で、初回に名前をつけて保存し、次回は名前を
選んで要約表示（案A）からインポートできること、上書き保存・
名前変更・削除、カラムが合わないCSVで止まることを実ブラウザで
通す。
"""
import psycopg
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_message, dialog_ok


def _csv(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


HOLDINGS_CSV = "コード,口座,平均取得単価,株数\n1111,特定,800,100\n"
TRUST_CSV = ("銘柄名,口座区分,保有数,基準価額,平均取得単価\n"
             "テストファンド,特定,10000,12000,11000\n")


def test_holdings_preset_save_select_overwrite_rename_delete(
        page, app_server, tmp_path, db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute("UPDATE stocks SET industry='電気機器'")
        conn.commit()
    page.goto(app_server + "/")
    page.click("#holding-import-open")
    dlg = page.locator("#holding-import-dialog")
    expect(dlg).to_be_visible()
    expect(dlg).to_contain_text("保存したカラム設定")
    dlg.locator("input[name=file]").set_input_files(
        _csv(tmp_path, "h.csv", HOLDINGS_CSV))
    dlg.locator("input[name=code_col]").fill("コード")
    dlg.locator("input[name=account_type_col]").fill("口座")
    dlg.locator("input[name=avg_price_col]").fill("平均取得単価")
    dlg.locator("input[name=shares_col]").fill("株数")
    dlg.locator("#holding-preset-save-name").fill("いつもの設定")
    page.click("#holding-import-run")
    expect(dialog_message(page)).to_contain_text(
        "カラム設定「いつもの設定」を保存しました")
    dialog_ok(page).click()

    # 次回: 名前を選ぶとカラム欄は畳まれ要約が出る（案A）
    page.click("#holding-import-open")
    expect(dlg).to_be_visible()
    select = dlg.locator("#holding-preset-select")
    expect(select.locator("option")).to_have_count(2)
    select.select_option(label="いつもの設定")
    expect(dlg.locator("#holding-preset-summary")).to_be_visible()
    expect(dlg.locator("#holding-preset-summary")).to_contain_text(
        "銘柄コード→「コード」")
    expect(dlg.locator("input[name=code_col]")).to_be_hidden()
    # 合わないCSVでは止まって何も取り込まない
    dlg.locator("input[name=file]").set_input_files(
        _csv(tmp_path, "bad.csv", "コード,口座\n1111,特定\n"))
    page.click("#holding-import-run")
    expect(dialog_message(page)).to_contain_text("何も取り込んでいません")
    expect(dialog_message(page)).to_contain_text("平均取得単価")
    dialog_ok(page).click()
    # 合うCSVならそのままインポートできる
    dlg.locator("input[name=file]").set_input_files(
        _csv(tmp_path, "h2.csv", HOLDINGS_CSV))
    page.click("#holding-import-run")
    expect(dialog_message(page)).to_contain_text("取り込み 1 件")
    dialog_ok(page).click()

    # 変更すると未保存表示と上書き保存が出る
    page.click("#holding-import-open")
    select.select_option(label="いつもの設定")
    dlg.locator("#holding-preset-details summary").click()
    dlg.locator("input[name=account_type_col]").fill("")
    expect(dlg.locator("#holding-preset-unsaved")).to_be_visible()
    dlg.locator("#holding-preset-overwrite").click()
    expect(dlg.locator("#holding-preset-unsaved")).to_be_hidden()

    # 名前変更（重複はインラインエラー）と削除
    dlg.locator("#holding-preset-rename").click()
    dlg.locator("#holding-preset-rename-name").fill("新しい名前")
    dlg.locator("#holding-preset-rename-save").click()
    expect(select).to_contain_text("新しい名前")
    dlg.locator("#holding-preset-delete").click()
    expect(dialog_message(page)).to_contain_text(
        "保有銘柄のデータは削除されません")
    expect(dialog_message(page)).to_contain_text("元に戻せません")
    dialog_danger(page).click()
    expect(dialog_message(page)).to_contain_text("削除しました")
    dialog_ok(page).click()
    expect(select.locator("option")).to_have_count(1)


def test_trust_preset_save_and_select(page, app_server, tmp_path):
    page.goto(app_server + "/")
    page.click("#trust-import-open")
    dlg = page.locator("#trust-import-dialog")
    expect(dlg).to_be_visible()
    dlg.locator("input[name=file]").set_input_files(
        _csv(tmp_path, "t.csv", TRUST_CSV))
    dlg.locator("input[name=fund_name_col]").fill("銘柄名")
    dlg.locator("input[name=account_type_col]").fill("口座区分")
    dlg.locator("input[name=units_col]").fill("保有数")
    dlg.locator("input[name=base_price_col]").fill("基準価額")
    dlg.locator("input[name=avg_acquisition_amount_col]").fill(
        "平均取得単価")
    dlg.locator("#trust-preset-save-name").fill("投信の設定")
    page.click("#trust-import-run")
    expect(dialog_message(page)).to_contain_text(
        "カラム設定「投信の設定」を保存しました")
    dialog_ok(page).click()

    page.click("#trust-import-open")
    select = dlg.locator("#trust-preset-select")
    expect(select.locator("option")).to_have_count(2)
    select.select_option(label="投信の設定")
    expect(dlg.locator("#trust-preset-summary")).to_contain_text(
        "ファンド名→「銘柄名」")
    expect(dlg.locator("input[name=fund_name_col]")).to_be_hidden()
    dlg.locator("input[name=file]").set_input_files(
        _csv(tmp_path, "t2.csv", TRUST_CSV))
    page.click("#trust-import-run")
    expect(dialog_message(page)).to_contain_text("取り込み 1 件")
    dialog_ok(page).click()
