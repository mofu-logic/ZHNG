"""Issue #252: 配当・優待マスタのフィルタ（E2E）。

当初はクライアント側の出し分けだったが、#262 単位Eでサーバ側
（DB）絞り込み＋部分更新へ移行した。チェック変更で再読み込み
なしに行が差し替わり、件数表示が連動することを確認する。
（移行後の詳細な確認は test_master_filter_sort_262.py。）
条件の定義: 配当あり＝1株配当>0、優待あり＝優待が「あり」、
保有中のみ＝holdings に行がある。

シード（tests_e2e/conftest.py の _seed に追加投入する）:
- 1111: 保有・配当40・優待あり
- 2222: 保有・配当30・優待 未設定
- 3333: 保有・マスタ行を足す（配当0・優待なし）
- 4444: 非保有・マスタ行を足す（配当40・優待あり）
"""
import psycopg
from playwright.sync_api import expect

MASTER_ROWS = "#master tbody tr"


def _add_master_rows(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto) VALUES ('3333', 0, 0), ('4444', 40, 40)"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES ('3333', 'なし', 0), ('4444', 'あり', 3000)"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.commit()


def _visible_codes(page):
    # サーバ側化後は合わない行は DOM から除かれる（非表示ではない）。
    rows = page.locator(MASTER_ROWS)
    codes = []
    for i in range(rows.count()):
        row = rows.nth(i)
        codes.append(row.locator("td.code").first.inner_text().split()[0])
    return codes


def _check(page, label):
    box = page.locator("label", has_text=label).locator(
        "input[type='checkbox']").first
    box.check()
    return box


def test_master_filter_filters_rows_without_reload(page, app_server, db_url):
    _add_master_rows(db_url)
    page.goto(app_server + "/master")
    expect(page.locator(MASTER_ROWS)).to_have_count(4)
    assert sorted(_visible_codes(page)) == ["1111", "2222", "3333", "4444"]
    expect(page.locator(".tbltoolbar .fcount")).to_contain_text("データ数：4件")

    # 再読み込みが起きていないことの目印（JS の状態が保たれる）。
    page.evaluate("window.__no_reload_marker = 42")
    url_before = page.url

    _check(page, "配当あり")
    expect(page.locator(MASTER_ROWS)).to_have_count(3)
    assert sorted(_visible_codes(page)) == ["1111", "2222", "4444"]
    expect(page.locator(".tbltoolbar .fcount")).to_contain_text("データ数：3件")
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42

    _check(page, "優待あり")
    expect(page.locator(MASTER_ROWS)).to_have_count(2)
    assert sorted(_visible_codes(page)) == ["1111", "4444"]
    expect(page.locator(".tbltoolbar .fcount")).to_contain_text("データ数：2件")

    _check(page, "保有中のみ")
    expect(page.locator(MASTER_ROWS)).to_have_count(1)
    assert sorted(_visible_codes(page)) == ["1111"]
    expect(page.locator(".tbltoolbar .fcount")).to_contain_text("データ数：1件")
    assert page.evaluate("window.__no_reload_marker") == 42


def test_master_align_dialog_initial_benefit_value(page, app_server):
    # 実績に合わせるダイアログの初期表示は、その銘柄の現在の
    # ステータス（1111 は「あり」）。「変更しない」は無い。
    page.goto(app_server + "/")
    row = page.locator("#holdings tbody tr").filter(has_text="1111")
    row.locator("button[data-holding-align]").click()
    select = page.locator(
        "#holding-align-form select[name='benefit_status']")
    expect(select).to_be_visible()
    assert select.input_value() == "あり"
    options = select.locator("option").all_text_contents()
    assert "変更しない" not in [o.strip() for o in options]
    assert "未設定" not in [o.strip() for o in options]
