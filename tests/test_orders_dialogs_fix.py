"""注文と株式イベント画面のダイアログ群の是正・第2弾（テスト作成担当）。

正本は docs/screens/transactions.md。本ファイルは実装に先立って
期待する振る舞いを固定するもので、対象の仕様は次の6点:

1. 行の操作ボタン（約定を追加／訂正／取消／削除）は状態に応じて
   隠すのではなく、常に4つとも表示し、使えないものを disabled
   にする。無効化の条件は現行の表示条件に対応させる:
   - 約定を追加: 取消済み、または約定済のとき使えない
   - 訂正: 訂正可能でないとき（can_correct が偽のとき）使えない
   - 取消: 取消済みのとき使えない
   - 削除: 常時使える
2. 注文の追加ダイアログ（買い・売り共通）:
   - 約定状態の選択肢は「注文中／一部約定／約定済」の3つだけ
     （売り側の現行の「自動」は外す）
   - 約定済を選んだら約定株数は注文株数で自動で埋まり、入力
     させない。約定株数の入力が要るのは一部約定のときだけ
     （動的な振る舞いは e2e 層で固定する）
   - ダイアログのタイトルと確定ボタンに対象（買い注文／
     売り注文）を明示する
3. 約定の追加ダイアログ:
   - 対象の注文の情報（注文株数と既に約定した株数）を編集不可
     で表示する
   - 約定単価の初期値は注文の単価（動的な初期値は e2e 層）
4. 訂正ダイアログ:
   - 訂正の役割の線引き（注文自体が違う場合は削除して登録
     し直す）をダイアログ内に明記する
   - 売却の訂正の影響プレビューに損益の前後比較を加える
     （POST /api/v1/sales/{id}/correction-preview の応答に
     profit_before／profit_after。損益が無い状態では null）
   - 影響確認後の確定ボタンは「この内容で訂正する」
5. 株式イベント: 日付のラベルを「効力発生日」に統一する
   （表の見出しと追加フォームのラベルの両方。ヒントは残す）
6. 銘柄コードの名前解決（DESIGN.md「銘柄コードの入力」の型）:
   買い注文の追加・売り注文の追加の銘柄コード欄、株式イベント
   追加の銘柄コード欄と「新しい銘柄コード」欄に適用する。
   引けないコードのときは確定ボタンを押せない（先行実装と
   同じく、確定ボタンは初期状態で無効で、解決できたら有効に
   なる。ページが解決 API を呼ぶ配線を持つことをここで固定
   し、実際の有効化の動きは e2e 層で固定する）

Red の確認（想定）: 現行コードはボタンを条件で出し分けており
disabled は付かない、売りの約定状態に「自動」が残る、約定追加
ダイアログに対象注文の情報が無い、訂正ダイアログに線引きの
明記が無く確定ボタンが「訂正する」のまま、プレビュー応答に
損益の前後が無い、株式イベントのラベルが「発生日」、名前解決
の配線が無いため、各アサーションで失敗する想定。セットアップ
由来のエラー（DB 接続・スキーマ）では失敗しないこと。
"""
import re
from html.parser import HTMLParser

import pytest

from test_trade_corrections_130b import (
    _buy,
    _filled_buy,
    _preview_sale,
    _sale,
    _seed_stock,
    d,
)

PAGE = "/orders-and-stock-events"
BUY_ROWS = "/orders-and-stock-events/buys/rows"
SALE_ROWS = "/orders-and-stock-events/sales/rows"

BUTTON_LABELS = ["約定を追加", "訂正", "取消", "削除"]


# ------------------------------------------------------------ page parsing


class _TableParser(HTMLParser):
    """Collect tables as {id, headers, rows} (rename テストと同じ流儀)。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._table = None
        self._section = None
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self._table = {"id": a.get("id"), "headers": [], "rows": []}
            self.tables.append(self._table)
        elif self._table is not None and tag in ("thead", "tbody"):
            self._section = tag
        elif self._table is not None and tag == "tr" and self._section == "tbody":
            self._row = []
            self._table["rows"].append(self._row)
        elif self._table is not None and tag in ("th", "td"):
            self._cell = {"text": "", "attrs": a}
            if self._section == "thead" and tag == "th":
                self._table["headers"].append(self._cell)
            elif self._section == "tbody" and tag == "td" and self._row is not None:
                self._row.append(self._cell)

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"] += data

    def handle_endtag(self, tag):
        if tag in ("th", "td"):
            self._cell = None
        elif tag in ("thead", "tbody"):
            self._section = None
        elif tag == "tr":
            self._row = None
        elif tag == "table":
            self._table = None


def _table_by_id(page, table_id):
    parser = _TableParser()
    parser.feed(page)
    for table in parser.tables:
        if table["id"] == table_id:
            return table
    raise AssertionError(f"table id={table_id!r} not found")


def _header_labels(table):
    return [h["text"].strip() for h in table["headers"]]


def _strip_tags(fragment):
    return re.sub(r"<[^>]+>", "", fragment).strip()


def _page(client):
    r = client.get(PAGE)
    assert r.status_code == 200, r.text[:400]
    return r.text


def _element_text_by_id(page, element_id):
    m = re.search(
        rf'<[^>]*\bid="{re.escape(element_id)}"[^>]*>(.*?)</[^>]+>',
        page, re.S,
    )
    assert m, f"element id={element_id!r} not found"
    return _strip_tags(m.group(1))


def _block_by_id(page, element_id):
    """id を持つ要素（ダイアログの overlay）の中身を抜き出す。"""
    m = re.search(
        rf'<div[^>]*\bid="{re.escape(element_id)}"[^>]*>(.*?)'
        rf'\n</div>\n',
        page, re.S,
    )
    assert m, f"block id={element_id!r} not found"
    return m.group(1)


def _form_block(page, form_id):
    m = re.search(
        rf'<form[^>]*id="{form_id}"[^>]*>(.*?)</form>', page, re.S
    )
    assert m, form_id
    return m.group(1)


def _submit_button(page, form_id):
    """フォームの確定ボタンの (attrs, テキスト) を返す。"""
    block = _form_block(page, form_id)
    m = re.search(
        r'<button([^>]*type="submit"[^>]*)>(.*?)</button>', block, re.S
    )
    assert m, f"submit button not found in form {form_id!r}"
    return m.group(1), _strip_tags(m.group(2))


def _select_options(page, form_id, select_name):
    block = _form_block(page, form_id)
    m = re.search(
        rf'<select[^>]*name="{select_name}"[^>]*>(.*?)</select>',
        block, re.S,
    )
    assert m, f"select name={select_name!r} not found in {form_id!r}"
    return [
        _strip_tags(opt)
        for opt in re.findall(r"<option[^>]*>(.*?)</option>", m.group(1), re.S)
    ]


def _row_buttons(fragment, kind, trade_id):
    """行フラグメントから対象行のボタンを [(ラベル, disabled)] で返す。

    行は data-del="{kind}" data-id="{trade_id}" を持つ削除ボタンを
    含む <tr> で特定する（買い・売りとも削除は常時表示される）。
    """
    for row in re.findall(r"<tr>(.*?)</tr>", fragment, re.S):
        if f'data-del="{kind}"' in row and f'data-id="{trade_id}"' in row:
            buttons = []
            for attrs, label in re.findall(
                r"<button([^>]*)>(.*?)</button>", row, re.S
            ):
                buttons.append((_strip_tags(label), "disabled" in attrs))
            return buttons
    raise AssertionError(f"row {kind}/{trade_id} not found in fragment")


def _assert_button_states(fragment, kind, trade_id, expected):
    """expected は {ラベル: disabled かどうか}。4つとも常時表示される。"""
    buttons = _row_buttons(fragment, kind, trade_id)
    labels = [label for label, _ in buttons]
    assert labels == BUTTON_LABELS, (
        f"操作ボタンは常に4つとも表示されるはず（実際: {labels}）"
    )
    states = dict(buttons)
    for label, disabled in expected.items():
        assert states[label] is disabled, (
            f"{label} の disabled は {disabled} のはず"
            f"（実際: {states}）"
        )


def _cancel_buy(client, lot_id):
    r = client.post(f"/api/v1/buys/{lot_id}/cancel")
    assert r.status_code == 200, r.text
    return r.json()


def _cancel_sale(client, sale_id):
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------- 1. 行の操作ボタンの無効化


def test_buy_row_buttons_ordering_state(client, db):
    _seed_stock(db)
    lot = _buy(client)  # 注文中（約定なし）: 訂正はできない
    fragment = client.get(BUY_ROWS).text
    _assert_button_states(fragment, "buys", lot["id"], {
        "約定を追加": False, "訂正": True, "取消": False, "削除": False,
    })


def test_buy_row_buttons_partial_state(client, db):
    _seed_stock(db)
    lot = _buy(
        client, executed_shares=30,
        executed_date=d(-5).isoformat(), status="一部約定")
    fragment = client.get(BUY_ROWS).text
    _assert_button_states(fragment, "buys", lot["id"], {
        "約定を追加": False, "訂正": False, "取消": False, "削除": False,
    })


def test_buy_row_buttons_filled_state(client, db):
    _seed_stock(db)
    lot = _filled_buy(client)  # 約定済: 約定を追加は使えない
    fragment = client.get(BUY_ROWS).text
    _assert_button_states(fragment, "buys", lot["id"], {
        "約定を追加": True, "訂正": False, "取消": False, "削除": False,
    })


def test_buy_row_buttons_cancelled_state(client, db):
    _seed_stock(db)
    lot = _buy(client)
    _cancel_buy(client, lot["id"])
    fragment = client.get(BUY_ROWS).text
    _assert_button_states(fragment, "buys", lot["id"], {
        "約定を追加": True, "訂正": True, "取消": True, "削除": False,
    })


def _fund_sales(client):
    """売りの各状態を作るための原資（買い 1000 株 @1000、約定済）。"""
    return _filled_buy(client, shares=1000, price=1000, on=-30)


def test_sale_row_buttons_ordering_state(client, db):
    _seed_stock(db)
    _fund_sales(client)
    sale = _sale(client, buy_price=None)  # 注文中（約定なし）
    fragment = client.get(SALE_ROWS).text
    _assert_button_states(fragment, "sales", sale["id"], {
        "約定を追加": False, "訂正": True, "取消": False, "削除": False,
    })


def test_sale_row_buttons_partial_state(client, db):
    _seed_stock(db)
    _fund_sales(client)
    sale = _sale(
        client, buy_price=None, executed_shares=30,
        executed_date=d(-5).isoformat())
    fragment = client.get(SALE_ROWS).text
    _assert_button_states(fragment, "sales", sale["id"], {
        "約定を追加": False, "訂正": False, "取消": False, "削除": False,
    })


def test_sale_row_buttons_filled_state(client, db):
    _seed_stock(db)
    _fund_sales(client)
    sale = _sale(
        client, buy_price=None, executed_shares=100,
        executed_date=d(-5).isoformat())
    fragment = client.get(SALE_ROWS).text
    _assert_button_states(fragment, "sales", sale["id"], {
        "約定を追加": True, "訂正": False, "取消": False, "削除": False,
    })


def test_sale_row_buttons_cancelled_state(client, db):
    _seed_stock(db)
    _fund_sales(client)
    sale = _sale(client, buy_price=None)
    _cancel_sale(client, sale["id"])
    fragment = client.get(SALE_ROWS).text
    _assert_button_states(fragment, "sales", sale["id"], {
        "約定を追加": True, "訂正": True, "取消": True, "削除": False,
    })


# --------------------------------- 2. 注文の追加ダイアログ（買い・売り共通）


@pytest.mark.parametrize("form_id", ["buy-form", "sell-form"])
def test_add_dialog_status_options_are_three(client, db, form_id):
    options = _select_options(_page(client), form_id, "status")
    assert sorted(options) == sorted(["注文中", "一部約定", "約定済"]), options
    assert "自動" not in options


def test_buy_add_dialog_title_and_submit_name_the_order(client, db):
    page = _page(client)
    assert _element_text_by_id(page, "buy-add-title") == "買い注文を追加"
    _, text = _submit_button(page, "buy-form")
    assert text == "買い注文を追加"


def test_sale_add_dialog_title_and_submit_name_the_order(client, db):
    page = _page(client)
    assert _element_text_by_id(page, "sell-add-title") == "売り注文を追加"
    _, text = _submit_button(page, "sell-form")
    assert text == "売り注文を追加"


# ------------------------------------------------- 3. 約定の追加ダイアログ


def test_exec_dialog_shows_target_order_info(client, db):
    block = _block_by_id(_page(client), "exec-add-overlay")
    text = _strip_tags(block)
    # 対象の注文の情報（注文株数と既に約定した株数）を編集不可で出す。
    assert "注文株数" in text
    assert any(
        word in text
        for word in ("既に約定した株数", "約定済み株数", "約定済株数")
    ), text


# ------------------------------------------------------- 4. 訂正ダイアログ


def test_correct_dialog_states_its_role(client, db):
    block = _block_by_id(_page(client), "correct-overlay")
    text = _strip_tags(block)
    # 線引き: 訂正は誤った約定を是正するもの。注文自体が違う場合は
    # 削除して登録し直す、とダイアログ内に明記する。
    assert "注文自体" in text
    assert "削除" in text
    assert "登録し直す" in text


def test_correct_apply_button_wording(client, db):
    page = _page(client)
    assert _element_text_by_id(page, "correct-apply") == "この内容で訂正する"


def _buy_and_filled_sale(client, *, buy_price=1000, sell_price=1200,
                         shares=100):
    """買い 100株 @1000 → 売り 100株 @1200（損益 20000）。"""
    _filled_buy(client, shares=100, price=buy_price, on=-30)
    return _sale(
        client, buy_price=None, sell_price=sell_price,
        sell_shares=shares, executed_shares=shares,
        executed_date=d(-10).isoformat(), status="約定済")


def test_sale_correction_preview_includes_profit_before_after(client, db):
    _seed_stock(db)
    sale = _buy_and_filled_sale(client)

    r = _preview_sale(client, sale["id"], d(-10), 100, 1100)
    assert r.status_code == 200, r.text
    body = r.json()
    # 売り単価 1200 → 1100 の訂正: 損益は 20000 → 10000。
    assert body.get("profit_before") == 20000, body
    assert body.get("profit_after") == 10000, body
    # 既存の前後値（保有株数・平均取得単価）も従来どおり返る。
    assert "shares_before" in body and "shares_after" in body


def test_sale_correction_preview_profit_is_null_when_no_profit(client, db):
    _seed_stock(db)
    sale = _buy_and_filled_sale(client)

    # 約定を0に戻す訂正では、訂正後の損益は無い（null）。
    r = client.post(
        f"/api/v1/sales/{sale['id']}/correction-preview",
        json={"executed_date": None, "executed_shares": 0, "price": 0})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("profit_before") == 20000, body
    assert "profit_after" in body and body["profit_after"] is None, body


# ------------------------------------------------------- 5. 株式イベント


def test_stock_events_table_header_uses_effective_date(client, db):
    table = _table_by_id(_page(client), "stock-events")
    labels = _header_labels(table)
    assert "効力発生日" in labels, labels
    assert "発生日" not in labels, labels


def test_stock_event_form_label_uses_effective_date_and_keeps_hint(
        client, db):
    block = _form_block(_page(client), "stock-event-form")
    m = re.search(
        r"<label>(?:(?!</label>).)*?<input type=\"date\""
        r" name=\"event_date\"[^>]*>(.*?)</label>",
        block, re.S)
    assert m, "event_date のラベルが見つかりません"
    label_text = _strip_tags(m.group(0))
    assert label_text.startswith("効力発生日"), label_text
    # 説明文（ヒント）は削らず残す。
    assert "効力発生日です" in label_text


# --------------------------------------------- 6. 銘柄コードの名前解決


def test_page_wires_stock_name_resolution(client, db):
    page = _page(client)
    assert "/api/v1/stocks/resolve/" in page


@pytest.mark.parametrize(
    "form_id", ["buy-form", "sell-form", "stock-event-form"])
def test_add_dialog_submit_disabled_until_code_resolves(client, db, form_id):
    # 先行実装（candidates／master／dashboard）と同じく、確定ボタンは
    # 初期状態で無効で、引けるコードを入れたときにだけ有効になる。
    attrs, _ = _submit_button(_page(client), form_id)
    assert "disabled" in attrs, f"{form_id} の確定ボタンが初期有効です"
