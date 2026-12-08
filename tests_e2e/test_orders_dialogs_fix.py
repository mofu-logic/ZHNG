"""注文と株式イベント画面のダイアログ群の是正・第2弾（e2e 層）。

正本は docs/screens/transactions.md。pytest 層
（tests/test_orders_dialogs_fix.py）がマークアップと API で固定
する仕様のうち、実ブラウザでないと確認できない振る舞いを固定
する:

- 行の操作ボタンが常に4つ表示され、状態に応じて無効化される
  見た目（買い・売り）
- 注文の追加ダイアログで、約定状態の選択に応じて約定株数欄の
  扱いが変わること（注文中では入力できない／一部約定では入力
  できる／約定済では注文株数で自動で埋まる）。約定済で登録
  すると約定株数＝注文株数で登録されること
- 売り注文の追加に「自動」の選択肢が無いこと
- 注文の追加ダイアログの初期状態が「注文中」で、約定株数欄が
  初期表示から入力できないこと（選択肢の並びの統一）
- 約定の追加ダイアログに対象注文の情報（注文株数・既に約定
  した株数）が出て、約定単価の初期値が注文の単価であること
- 訂正ダイアログに役割の線引きが明記され、売却の訂正プレ
  ビューに損益の前後が出て、確定ボタンが「この内容で訂正
  する」であること
- 株式イベントの見出しとラベルが「効力発生日」であること
- 銘柄コードの名前解決: 引けるコードで銘柄名が表示され確定
  ボタンが有効になり、引けないコードでは確定ボタンが無効
  のままであること（買い・売り・株式イベント・新しい銘柄
  コード）

実ネットワークに依存しないため、「引けるコード」はシード
済みの銘柄コード（1111〜4444）だけを使い、「引けないコード」
には名前解決の対象にならない形式（桁不足）のコードを使う
（未知コードの取得経路は踏まない）。
"""

import re

import psycopg
from playwright.sync_api import expect

from helpers import dialog_message, dialog_ok

PAGE_PATH = "/orders-and-stock-events"
BUY_ROWS = "#buys tbody tr"
SALE_ROWS = "#sales tbody tr"
BUTTON_LABELS = ["約定を追加", "訂正", "取消", "削除"]
BROKER = "e2e証券"


# ------------------------------------------------------------ 補助


def _insert_broker(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO brokers(name) VALUES (%s)"
            " ON CONFLICT DO NOTHING",
            (BROKER,),
        )
        conn.commit()


def _api_create(page, app_server, path, payload):
    r = page.request.post(app_server + path, data=payload)
    assert r.ok, f"POST {path}: {r.status} {r.text()[:300]}"
    return r.json()


def _create_buy(page, app_server, **over):
    payload = {
        "code": "4444",
        "name": None,
        "avg_price": 1000,
        "shares": 100,
        "executed_shares": 0,
        "executed_date": None,
        "order_start_date": "2026-01-05",
        "status": "注文中",
        "account_type": "特定",
    }
    payload.update(over)
    return _api_create(page, app_server, "/api/v1/buys", payload)


def _create_filled_buy(page, app_server, **over):
    over.setdefault("executed_shares", over.get("shares", 100))
    over.setdefault("executed_date", "2026-01-10")
    over.setdefault("status", "約定済")
    return _create_buy(page, app_server, **over)


def _create_sale(page, app_server, **over):
    payload = {
        "code": "4444",
        "name": None,
        "buy_price": None,
        "sell_price": 1200,
        "sell_shares": 100,
        "executed_shares": 0,
        "executed_date": None,
        "order_start_date": "2026-01-15",
        "status": "注文中",
        "account_type": "特定",
    }
    payload.update(over)
    return _api_create(page, app_server, "/api/v1/sales", payload)


def _create_filled_sale(page, app_server, **over):
    over.setdefault("executed_shares", over.get("sell_shares", 100))
    over.setdefault("executed_date", "2026-01-20")
    over.setdefault("status", "約定済")
    return _create_sale(page, app_server, **over)


def _row_buttons(row):
    """行の操作ボタンを [(ラベル, disabled)] の並びで返す。"""
    buttons = row.locator("td").last.locator("button")
    result = []
    for i in range(buttons.count()):
        btn = buttons.nth(i)
        result.append((btn.inner_text().strip(), btn.is_disabled()))
    return result


def _assert_button_states(row, expected):
    buttons = _row_buttons(row)
    labels = [label for label, _ in buttons]
    assert labels == BUTTON_LABELS, (
        f"操作ボタンは常に4つとも表示されるはず（実際: {labels}）"
    )
    states = dict(buttons)
    for label, disabled in expected.items():
        assert states[label] is disabled, (
            f"{label} の disabled は {disabled} のはず（実際: {states}）"
        )


def _executed_unavailable(field):
    """約定株数欄に入力できない状態か（無効化または非表示）。"""
    return field.is_disabled() or not field.is_visible()


def _activate_tab(page, tab):
    page.click(f".tab[data-tab='{tab}']")


# ------------------------------------------- 1. 行の操作ボタンの無効化


def test_buy_row_buttons_disabled_by_state(page, app_server):
    filled = _create_filled_buy(page, app_server, code="4444")
    ordering = _create_buy(page, app_server, code="2222", shares=50)
    cancelled = _create_buy(page, app_server, code="3333", shares=50)
    r = page.request.post(
        app_server + f"/api/v1/buys/{cancelled['id']}/cancel")
    assert r.ok, r.text()[:300]

    page.goto(app_server + PAGE_PATH)

    filled_row = page.locator(BUY_ROWS).filter(has_text="4444")
    expect(filled_row).to_have_count(1)
    _assert_button_states(filled_row, {
        "約定を追加": True, "訂正": False, "取消": False, "削除": False,
    })

    ordering_row = (
        page.locator(BUY_ROWS)
        .filter(has_text="2222").filter(has_text="0 / 50"))
    expect(ordering_row).to_have_count(1)
    _assert_button_states(ordering_row, {
        "約定を追加": False, "訂正": True, "取消": False, "削除": False,
    })

    cancelled_row = (
        page.locator(BUY_ROWS)
        .filter(has_text="3333").filter(has_text="取消済み"))
    expect(cancelled_row).to_have_count(1)
    _assert_button_states(cancelled_row, {
        "約定を追加": True, "訂正": True, "取消": True, "削除": False,
    })
    assert ordering["id"] != filled["id"]


def test_sale_row_buttons_disabled_by_state(page, app_server):
    _create_filled_buy(page, app_server, code="4444", shares=1000)
    _create_filled_sale(page, app_server, code="4444")
    _create_sale(page, app_server, code="4444")

    page.goto(app_server + PAGE_PATH)
    _activate_tab(page, "sell")

    filled_row = (
        page.locator(SALE_ROWS)
        .filter(has_text="4444").filter(has_text="100 / 100"))
    expect(filled_row).to_have_count(1)
    _assert_button_states(filled_row, {
        "約定を追加": True, "訂正": False, "取消": False, "削除": False,
    })

    ordering_row = (
        page.locator(SALE_ROWS)
        .filter(has_text="4444").filter(has_text="0 / 100")
        # 「100 / 100」は部分文字列として「0 / 100」を含むため、
        # 約定済みの行を has_not_text で除く（テスト側の都合）。
        .filter(has_not_text="100 / 100"))
    expect(ordering_row).to_have_count(1)
    _assert_button_states(ordering_row, {
        "約定を追加": False, "訂正": True, "取消": False, "削除": False,
    })


# ------------------------------- 2. 注文の追加ダイアログの約定状態まわり


def test_buy_dialog_status_controls_executed_shares(
        page, app_server, db_url):
    _insert_broker(db_url)
    page.goto(app_server + PAGE_PATH)
    page.click("#buy-add-open")
    form = page.locator("#buy-form")
    status = form.locator("select[name='status']")
    executed = form.locator("input[name='executed_shares']")
    shares = form.locator("input[name='shares']")

    # 一部約定のときだけ約定株数を入力できる。
    status.select_option(label="一部約定")
    assert not _executed_unavailable(executed)
    executed.fill("30")

    # 注文中では入力させない。
    status.select_option(label="注文中")
    assert _executed_unavailable(executed), "注文中では約定株数を入力できないはず"

    # 約定済では注文株数で自動で埋まり、入力させない。
    shares.fill("40")
    status.select_option(label="約定済")
    assert _executed_unavailable(executed), "約定済では約定株数を入力できないはず"
    assert executed.input_value() == "40"

    # 約定済で登録すると、約定株数＝注文株数で登録される。
    form.locator("input[name='code']").fill("4444")
    overlay = page.locator("#buy-add-overlay")
    expect(overlay).to_contain_text("ノート工業")
    submit = form.locator("button[type='submit']")
    expect(submit).to_be_enabled()
    form.locator("select[name='account_type']").select_option("特定")
    form.locator("select[name='broker']").select_option(BROKER)
    form.locator("input[name='avg_price']").fill("1000")
    form.locator("input[name='order_start_date']").fill("2026-01-05")
    form.locator("input[name='executed_date']").fill("2026-01-06")
    submit.click()

    expect(dialog_message(page)).to_contain_text("買い注文を追加しました")
    dialog_ok(page).click()
    row = page.locator(BUY_ROWS).filter(has_text="4444")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("40 / 40")


def test_buy_dialog_initial_status_is_pending_and_executed_disabled(
        page, app_server):
    """買い追加ダイアログの初期状態（何も触らず開いた直後）。

    約定状態セレクトの先頭が初期選択になるため、選択肢の並びが
    「注文中／一部約定／約定済」であれば初期状態は「注文中」に
    なり、初期表示の sync() で約定株数欄は入力不可になる。
    """
    page.goto(app_server + PAGE_PATH)
    page.click("#buy-add-open")
    form = page.locator("#buy-form")
    status = form.locator("select[name='status']")
    options = [
        text.strip()
        for text in status.locator("option").all_text_contents()
    ]
    assert options == ["注文中", "一部約定", "約定済"], options
    assert status.input_value() == "注文中", (
        f"買い注文の追加ダイアログの初期状態は「注文中」のはず"
        f"（実際: {status.input_value()}）"
    )
    executed = form.locator("input[name='executed_shares']")
    assert _executed_unavailable(executed), (
        "初期状態「注文中」では約定株数を入力できないはず"
    )


def test_sale_dialog_initial_status_is_pending_and_executed_disabled(
        page, app_server):
    """売り追加ダイアログの初期状態（回帰防止）。"""
    page.goto(app_server + PAGE_PATH)
    _activate_tab(page, "sell")
    page.click("#sell-add-open")
    form = page.locator("#sell-form")
    status = form.locator("select[name='status']")
    options = [
        text.strip()
        for text in status.locator("option").all_text_contents()
    ]
    assert options == ["注文中", "一部約定", "約定済"], options
    assert status.input_value() == "注文中", (
        f"売り注文の追加ダイアログの初期状態は「注文中」のはず"
        f"（実際: {status.input_value()}）"
    )
    executed = form.locator("input[name='executed_shares']")
    assert _executed_unavailable(executed), (
        "初期状態「注文中」では約定株数を入力できないはず"
    )


def test_sale_dialog_status_options_and_executed_shares(page, app_server):
    page.goto(app_server + PAGE_PATH)
    _activate_tab(page, "sell")
    page.click("#sell-add-open")
    form = page.locator("#sell-form")
    status = form.locator("select[name='status']")

    options = [
        text.strip()
        for text in status.locator("option").all_text_contents()
    ]
    assert sorted(options) == sorted(["注文中", "一部約定", "約定済"]), options
    assert "自動" not in options

    executed = form.locator("input[name='executed_shares']")
    status.select_option(label="注文中")
    assert _executed_unavailable(executed), "注文中では約定株数を入力できないはず"
    status.select_option(label="一部約定")
    assert not _executed_unavailable(executed)


# ------------------------------------------------- 3. 約定の追加ダイアログ


def test_exec_dialog_shows_order_info_and_default_price(page, app_server):
    _create_buy(
        page, app_server, code="4444", shares=100, executed_shares=30,
        executed_date="2026-01-10", status="一部約定")
    page.goto(app_server + PAGE_PATH)

    row = page.locator(BUY_ROWS).filter(has_text="4444")
    expect(row).to_have_count(1)
    row.locator("button[data-exec]").click()

    overlay = page.locator("#exec-add-overlay")
    expect(overlay).to_be_visible()
    # 対象の注文の情報（注文株数 100 と既に約定した株数 30）が出る。
    expect(overlay).to_contain_text("注文株数")
    expect(overlay).to_contain_text("100")
    expect(overlay).to_contain_text("30")
    # 約定単価の初期値は注文の単価（買い単価 1000）。
    price = overlay.locator("input[name='price']")
    assert float(price.input_value()) == 1000


# ------------------------------------------------------- 4. 訂正ダイアログ


def test_sale_correction_preview_shows_profit_and_apply_label(
        page, app_server):
    _create_filled_buy(page, app_server, code="4444", shares=100)
    _create_filled_sale(page, app_server, code="4444")
    page.goto(app_server + PAGE_PATH)
    _activate_tab(page, "sell")

    row = page.locator(SALE_ROWS).filter(has_text="4444")
    expect(row).to_have_count(1)
    row.locator("button[data-correct]").click()

    overlay = page.locator("#correct-overlay")
    expect(overlay).to_be_visible()
    # 訂正の役割の線引き（注文自体が違う場合は削除して登録し直す）。
    expect(overlay).to_contain_text("削除")
    expect(overlay).to_contain_text("登録し直す")

    form = page.locator("#correct-form")
    form.locator("input[name='price']").fill("1100")
    form.locator("button[type='submit']").click()

    preview = page.locator("#correct-preview")
    expect(preview).to_be_visible()
    # 損益の前後（20000 → 10000）が出る。
    expect(preview).to_contain_text("損益")
    expect(preview).to_contain_text(re.compile(r"20,?000"))
    expect(preview).to_contain_text(re.compile(r"10,?000"))

    apply_btn = page.locator("#correct-apply")
    expect(apply_btn).to_have_text("この内容で訂正する")


# ------------------------------------------------------- 5. 株式イベント


def test_stock_event_labels_use_effective_date(page, app_server):
    page.goto(app_server + PAGE_PATH)
    _activate_tab(page, "stock-events")

    headers = page.locator("#stock-events thead th")
    expect(headers.filter(has_text="効力発生日")).to_have_count(1)

    page.click("#stock-event-add-open")
    form = page.locator("#stock-event-form")
    date_label = form.locator("label", has=page.locator(
        "input[name='event_date']"))
    expect(date_label).to_contain_text("効力発生日")
    # 説明文（ヒント）は残る。
    expect(date_label).to_contain_text("効力発生日です")


# --------------------------------------------- 6. 銘柄コードの名前解決


def test_name_resolution_buy_and_sale_dialogs(page, app_server):
    page.goto(app_server + PAGE_PATH)

    page.click("#buy-add-open")
    buy_form = page.locator("#buy-form")
    buy_submit = buy_form.locator("button[type='submit']")
    expect(buy_submit).to_be_disabled()
    buy_form.locator("input[name='code']").fill("1111")
    expect(page.locator("#buy-add-overlay")).to_contain_text("テスト電気")
    expect(buy_submit).to_be_enabled()
    # 引けないコードに変えると、確定ボタンは無効に戻る。
    buy_form.locator("input[name='code']").fill("12")
    expect(buy_submit).to_be_disabled()
    page.click("#buy-add-cancel")

    _activate_tab(page, "sell")
    page.click("#sell-add-open")
    sell_form = page.locator("#sell-form")
    sell_submit = sell_form.locator("button[type='submit']")
    expect(sell_submit).to_be_disabled()
    sell_form.locator("input[name='code']").fill("2222")
    expect(page.locator("#sell-add-overlay")).to_contain_text("サンプル食品")
    expect(sell_submit).to_be_enabled()


def test_name_resolution_stock_event_and_new_code(page, app_server):
    page.goto(app_server + PAGE_PATH)
    _activate_tab(page, "stock-events")
    page.click("#stock-event-add-open")

    form = page.locator("#stock-event-form")
    submit = form.locator("button[type='submit']")
    expect(submit).to_be_disabled()
    form.locator("input[name='code']").fill("3333")
    expect(page.locator("#stock-event-add-overlay")).to_contain_text(
        "モデル銀行")
    expect(submit).to_be_enabled()

    # 「新しい銘柄コード」欄にも名前解決が付く。
    form.locator("select[name='kind']").select_option("code_change")
    form.locator("input[name='new_code']").fill("12")
    expect(submit).to_be_disabled()
    form.locator("input[name='new_code']").fill("1111")
    expect(page.locator("#stock-event-add-overlay")).to_contain_text(
        "テスト電気")
    expect(submit).to_be_enabled()
