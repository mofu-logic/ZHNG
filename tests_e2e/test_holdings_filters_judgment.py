"""保有銘柄一覧: 証券会社／売却候補フィルタ、クリア、判断日（E2E）。

仕様（docs/screens/holdings.md、合意済み）:
- #f-broker で証券会社を選ぶと、その証券会社の保有だけになる。
- #f-funding（売却候補のみ）を入れると売却候補だけになる。
- #f-clear で全フィルタが初期状態に戻り、行が全件に戻る
  （ソート状態はクリア対象外）。
- 判断の編集で値を変えて保存すると判断日が当日（JST）になり、
  変更せずに保存しても判断日は変わらない。ダイアログに日付
  入力（input[type=date]）は無い。

シード（tests_e2e/conftest.py）: 1111 テスト電気（特定・100株）／
2222 サンプル食品（特定・200株）／3333 モデル銀行（NISA・50株）。
証券会社はシードに無いため、テスト専用の一意な名前で brokers と
holdings.broker を DB から直接用意する（brokers は TRUNCATE
対象外なので、使い終わったらテスト内で掃除する）。
"""
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
from playwright.sync_api import expect

ROWS = "#holdings tbody tr"
BROKER_A = "E2Eフィルタ証券A"
BROKER_B = "E2Eフィルタ証券B"


def _codes(page):
    return [c.strip() for c in
            page.locator("#holdings tbody td.code").all_text_contents()]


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
    assert actual == expected, f"行: 期待={expected} 実際={actual}"


def _today():
    return datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()


def _setup_brokers(db_url):
    """1111/3333 を A証券、2222 を B証券にする。"""
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO brokers(name) VALUES (%s), (%s)"
            " ON CONFLICT(name) DO NOTHING",
            (BROKER_A, BROKER_B),
        )
        conn.execute(
            "UPDATE holdings SET broker = %s WHERE code IN ('1111', '3333')",
            (BROKER_A,),
        )
        conn.execute(
            "UPDATE holdings SET broker = %s WHERE code = '2222'",
            (BROKER_B,),
        )


def _cleanup_brokers(db_url):
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            "UPDATE holdings SET broker = NULL WHERE broker IN (%s, %s)",
            (BROKER_A, BROKER_B),
        )
        conn.execute(
            "DELETE FROM brokers WHERE name IN (%s, %s)",
            (BROKER_A, BROKER_B),
        )


def _set_funding(db_url, code, value):
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO stock_judgments(code, funding_target)"
            " VALUES (%s, %s)"
            " ON CONFLICT(code) DO UPDATE"
            " SET funding_target = EXCLUDED.funding_target",
            (code, value),
        )


def _judgment_on_cell(page, code):
    """その銘柄の行の判断日セル（.date は判断日のみ: 買付日列は削除済み）。"""
    row = page.locator(ROWS, has_text=code).first
    return row.locator("td.date").nth(0)


# ---------------------------------------------------------- 証券会社

def test_broker_filter_narrows_rows(page, app_server, db_url):
    _setup_brokers(db_url)
    try:
        page.goto(app_server + "/")
        expect(page.locator(ROWS)).to_have_count(3)

        select = page.locator("#f-broker")
        expect(select).to_be_visible()
        # 先頭は「すべて」（value=""）、続いて名前順。
        options = select.locator("option").all_text_contents()
        assert options[0].strip() == "すべて", options
        assert BROKER_A in [o.strip() for o in options]
        assert BROKER_B in [o.strip() for o in options]

        select.select_option(BROKER_A)
        _expect_codes(page, ["1111", "3333"])

        select.select_option(BROKER_B)
        _expect_codes(page, ["2222"])

        select.select_option("")
        _expect_codes(page, ["1111", "2222", "3333"])
    finally:
        _cleanup_brokers(db_url)


# ---------------------------------------------------------- 売却候補

def test_funding_only_filter_narrows_rows(page, app_server, db_url):
    _set_funding(db_url, "2222", True)
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)

    checkbox = page.locator("#f-funding")
    expect(checkbox).to_be_visible()
    checkbox.check()
    _expect_codes(page, ["2222"])

    checkbox.uncheck()
    _expect_codes(page, ["1111", "2222", "3333"])


def test_funding_only_via_judgment_editor(page, app_server, db_url):
    # 判断の編集 UI 経由で 1111 を売却候補にしてから絞る。
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)
    row = page.locator(ROWS, has_text="1111").first
    row.locator("button[data-edit-judgment]").click()
    dlg = page.locator("body > .dlg-overlay").last.locator(".dlg")
    expect(dlg.locator(".dlg-title")).to_contain_text("1111")
    dlg.locator("label", has_text="売却候補").locator("input[type=checkbox]").check()
    with page.expect_response(
        lambda r: "/api/v1/stock-judgments/" in r.url
        and r.request.method == "PUT"
    ):
        dlg.locator(".dlg-btns button:not(.dlg-cancel)").click()
    _wait_app_reload(page)
    page.locator("#f-funding").check()
    _expect_codes(page, ["1111"])


# -------------------------------------------------------------- クリア

def test_clear_button_resets_all_filters(page, app_server, db_url):
    _setup_brokers(db_url)
    _set_funding(db_url, "2222", True)
    try:
        page.goto(app_server + "/")
        expect(page.locator(ROWS)).to_have_count(3)

        # 複数の条件を入れる（検索・口座・証券会社・売却候補・
        # 損益・利回り種別・下限・上限・方針の選び方）。
        page.locator("#f-q").fill("サンプル")
        page.locator("#f-account").select_option("NISA")
        page.locator("#f-broker").select_option(BROKER_B)
        page.locator("#f-funding").check()
        page.locator("#f-pnl").select_option("neg")
        page.locator("#f-yield-type").select_option("ybuy")
        page.locator("#f-yield").fill("1")
        page.locator("#f-yield-max").fill("9")
        page.locator(
            'input[name="f-policy-match"][value="all"]'
        ).check()
        # 方針チェックを1つ入れる（DOM 構築後に存在する）。
        checks = page.locator("#f-policy-checks input[type=checkbox]")
        if checks.count():
            checks.first.check()

        page.locator("#f-clear").click()
        _expect_codes(page, ["1111", "2222", "3333"])
        expect(page.locator(".tbltoolbar .fcount")).to_contain_text(
            "データ数：3件")

        # 各コントロールが初期状態に戻っていること。
        assert page.locator("#f-q").input_value() == ""
        assert page.locator("#f-account").input_value() == ""
        assert page.locator("#f-broker").input_value() == ""
        assert not page.locator("#f-funding").is_checked()
        assert page.locator("#f-pnl").input_value() == ""
        assert page.locator("#f-yield-type").input_value() == "ynow"
        assert page.locator("#f-yield").input_value() == ""
        assert page.locator("#f-yield-max").input_value() == ""
        assert page.locator(
            'input[name="f-policy-match"][value="any"]'
        ).is_checked()
        for i in range(checks.count()):
            assert not checks.nth(i).is_checked()
    finally:
        _cleanup_brokers(db_url)


# -------------------------------------------------------------- 判断日

def _open_judgment_editor(page, code):
    row = page.locator(ROWS, has_text=code).first
    row.locator("button[data-edit-judgment]").click()
    dlg = page.locator("body > .dlg-overlay").last.locator(".dlg")
    expect(dlg.locator(".dlg-title")).to_contain_text(code)
    return dlg


def _wait_app_reload(page):
    """保存成功時にアプリ自身が行う location.reload() の完了を待つ。

    テスト側の page.reload() と重なると ERR_ABORTED になるため、
    保存直後は自分で reload せず、アプリの再読み込みに任せる。
    """
    try:
        page.wait_for_load_state("load", timeout=5000)
    except Exception:
        pass
    expect(page.locator(ROWS)).to_have_count(3)


def _save_judgment_editor(page, dlg):
    with page.expect_response(
        lambda r: "/api/v1/stock-judgments/" in r.url
        and r.request.method == "PUT"
    ):
        dlg.locator(".dlg-btns button:not(.dlg-cancel)").click()


def test_judgment_date_auto_updates_and_dialog_has_no_date_input(
    page, app_server, db_url
):
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)

    dlg = _open_judgment_editor(page, "1111")
    # ダイアログに日付入力が無いこと。
    expect(dlg.locator("input[type=date]")).to_have_count(0)
    # メモを変更して保存する。
    dlg.locator("textarea").fill("E2Eで判断メモを変更")
    _save_judgment_editor(page, dlg)
    _wait_app_reload(page)
    expect(_judgment_on_cell(page, "1111")).to_have_text(_today())

    # もう一度開いて変更せずに保存しても判断日は変わらない。
    # （当日同士では見分けが付かないため、DB の判断日を過去へ
    # 戻してから無変更保存し、過去のままであることを見る。）
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            "UPDATE stock_judgments SET judgment_on = DATE '2020-01-01'"
            " WHERE code = '1111'"
        )
    page.reload()
    expect(_judgment_on_cell(page, "1111")).to_have_text("2020-01-01")
    dlg = _open_judgment_editor(page, "1111")
    expect(dlg.locator("input[type=date]")).to_have_count(0)
    _save_judgment_editor(page, dlg)
    _wait_app_reload(page)
    expect(_judgment_on_cell(page, "1111")).to_have_text("2020-01-01")
