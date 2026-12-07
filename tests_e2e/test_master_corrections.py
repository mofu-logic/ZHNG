"""配当・優待マスタ画面の是正（E2E）。

画面仕様 docs/screens/master.md の5点を実ブラウザで確認する:
1. 利回り（現在値）／優待込み（現在値）の列がある。
2. 削除ボタン: 保有中は表示されたまま無効、未保有は有効。
3. 主アクション「配当・優待マスタに追加」がフィルタ群より上に
   あり、件数表示が表直上のツールバー行（.tbltoolbar）の左端。
4. 優待の状態フィルタ（#mf-benefit-status）でサーバ側の
   絞り込みが部分更新（再読み込みなし）で差し替わる。
5. 追加フォームの銘柄コード入力で名前解決し、引けないコード
   では追加ボタンが押せない。

シード（tests_e2e/conftest.py）＋本ファイルの追加行:
- 1111: 保有・配当40・優待あり・現在値1000
- 2222: 保有・配当30・優待 未設定
- 3333: 保有・マスタ行を足す（配当0・優待なし）
- 4444: 非保有・マスタ行を足す（配当40・優待廃止）
"""
import psycopg
from playwright.sync_api import expect

ROWS = "#master tbody tr"


def _add_master_rows(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto) VALUES ('3333', 0, 0), ('4444', 40, 40)"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES ('3333', 'なし', 0), ('4444', '廃止', 3000)"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.commit()


def _codes(page):
    cells = page.locator("#master tbody td.code")
    return [cells.nth(i).inner_text().split()[0]
            for i in range(cells.count())]


def test_master_yield_columns_and_delete_buttons(page, app_server, db_url):
    _add_master_rows(db_url)
    page.goto(app_server + "/master")
    headers = page.locator("#master thead th").all_text_contents()
    headers = [h.strip() for h in headers]
    assert "利回り（現在値）" in headers, headers
    assert "優待込み（現在値）" in headers, headers

    held_row = page.locator(ROWS).filter(has_text="1111")
    delete_held = held_row.locator("button[data-delete-benefit]")
    expect(delete_held).to_have_count(1)
    expect(delete_held).to_be_visible()
    expect(delete_held).to_be_disabled()
    expect(delete_held).to_have_text("削除")
    # 編集の隣にある。
    expect(held_row.locator("button[data-edit-benefit]")).to_have_count(1)

    unheld_row = page.locator(ROWS).filter(has_text="4444")
    delete_unheld = unheld_row.locator("button[data-delete-benefit]")
    expect(delete_unheld).to_have_count(1)
    expect(delete_unheld).to_be_enabled()


def test_master_main_action_above_filters_and_count_in_toolbar(
        page, app_server, db_url):
    _add_master_rows(db_url)
    page.goto(app_server + "/master")
    add_btn = page.get_by_role(
        "button", name="配当・優待マスタに追加", exact=True)
    expect(add_btn).to_be_visible()
    filters_box = page.locator(".filters").bounding_box()
    add_box = add_btn.bounding_box()
    assert add_box["y"] < filters_box["y"], (
        "主アクションはフィルタ群より上にあるはずです")

    toolbar = page.locator(".tbltoolbar")
    expect(toolbar.locator(".fcount")).to_contain_text("データ数：4件")
    toolbar_box = toolbar.bounding_box()
    table_box = page.locator("#master").bounding_box()
    count_box = toolbar.locator(".fcount").bounding_box()
    assert toolbar_box["y"] < table_box["y"]
    # 件数表示はツールバー行の左端。
    assert abs(count_box["x"] - toolbar_box["x"]) < 2


def test_master_benefit_status_filter_without_reload(
        page, app_server, db_url):
    _add_master_rows(db_url)
    page.goto(app_server + "/master")
    expect(page.locator(ROWS)).to_have_count(4)
    page.evaluate("window.__no_reload_marker = 42")

    select = page.locator("#mf-benefit-status")
    expect(select).to_be_visible()
    options = [o.strip() for o in
               select.locator("option").all_text_contents() if o.strip()]
    assert options == ["未設定", "なし", "あり", "廃止"], options

    # 行数が変わる絞り込みでも、/master/rows の応答完了を待ってから読む。
    with page.expect_response(lambda r: "/master/rows" in r.url):
        select.select_option(label="廃止")
    expect(page.locator(ROWS)).to_have_count(1)
    expect(page.locator("#master tbody td.code").first).to_contain_text(
        "4444")
    assert _codes(page) == ["4444"]
    expect(page.locator(".tbltoolbar .fcount")).to_contain_text(
        "データ数：1件")
    assert page.evaluate("window.__no_reload_marker") == 42

    # 行数が変わらない絞り込み（1件→1件）では行数だけでは完了を
    # 判断できないため、応答完了に加えて行の内容の変化まで待つ。
    with page.expect_response(lambda r: "/master/rows" in r.url):
        select.select_option(label="未設定")
    expect(page.locator(ROWS)).to_have_count(1)
    expect(page.locator("#master tbody td.code").first).to_contain_text(
        "2222")
    assert _codes(page) == ["2222"]
    assert page.evaluate("window.__no_reload_marker") == 42


def test_master_add_form_resolve_gates_submit(page, app_server, db_url):
    _add_master_rows(db_url)
    page.goto(app_server + "/master")
    submit = page.locator("#master-add-form button[type='submit']")
    expect(submit).to_be_disabled()

    code_input = page.locator("#master-add-form input[name='code']")
    # 形式が引けないコードでは押せないまま。
    code_input.fill("12")
    expect(submit).to_be_disabled()

    # マスタにあるコードは名前解決でき、銘柄名が出て押せる。
    code_input.fill("1111")
    expect(page.locator("#master-add-preview")).to_contain_text(
        "テスト電気")
    expect(submit).to_be_enabled()
