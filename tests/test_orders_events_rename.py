"""取引履歴画面の是正・第1弾: 「注文と株式イベント」への改名、
3ビュー化、買い／売り表への証券会社列追加、用語統一。

正本は docs/screens/transactions.md。本ファイルは実装に先立って
期待する振る舞いを固定するもので、対象の仕様は次のとおり:

1. 画面名「取引履歴」→「注文と株式イベント」。パスも
   /history → /orders-and-stock-events に変更し、旧パスは残さない。
2. 行フラグメントのパスも追随する:
   /orders-and-stock-events/buys/rows
   /orders-and-stock-events/sales/rows
   /orders-and-stock-events/stock-events/rows
3. 「売買」の統合ビューを廃止し、買い注文／売り注文／株式イベント
   の3ビュー並列（タブ）にする。「購入履歴」「売却履歴」という
   表示は無くなる。
4. 買い注文・売り注文の表に「証券会社」列を追加する。列順は
   …約定状態／口座／証券会社／買い単価（売り単価）…とし、行には
   その取引の証券会社名を表示する。証券会社列も他の列と同様に
   サーバ側ソートできる（sort キーは列の data-sort 属性で、
   既存の列と同じ流儀。買い・売り両表）。
5. 用語統一: 列見出し・フォームラベル「購入契機」→「買い契機」。
   追加ボタンは「買い注文を追加」「売り注文を追加」（開くボタン・
   ダイアログタイトル・確定ボタンとも同じ文言）。空状態文言は
   「買い注文はまだありません。」「売り注文はまだありません。」
6. サイドバーのリンクは href=/orders-and-stock-events、
   ラベル「注文と株式イベント」。

Red の確認（想定）: 現行コードは旧パス・旧タブ構成・旧文言のまま
で証券会社列も無いため、上記の各アサーションで失敗する想定。
セットアップ由来のエラー（DB 接続・スキーマ）では失敗しないこと。
証券会社ソートの sort キーは実装の data-sort 属性から読み取る
（キーの具体値は既存列の流儀に委ね、ここでは固定しない）。
"""
import re
from html.parser import HTMLParser

import pytest

NEW_PAGE = "/orders-and-stock-events"
OLD_PAGE = "/history"
NEW_BUY_ROWS = "/orders-and-stock-events/buys/rows"
NEW_SALE_ROWS = "/orders-and-stock-events/sales/rows"
NEW_EVENT_ROWS = "/orders-and-stock-events/stock-events/rows"
OLD_BUY_ROWS = "/history/buys/rows"
OLD_SALE_ROWS = "/history/sales/rows"
OLD_EVENT_ROWS = "/history/stock-events/rows"

BROKER_A = "A証券"
BROKER_B = "B証券"
BROKER_C = "C証券"


# ------------------------------------------------------------ page parsing


class _TableParser(HTMLParser):
    """Collect tables as {id, headers, rows}; a cell is {text, attrs}."""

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


def _header_index(table, label):
    labels = _header_labels(table)
    assert label in labels, f"header {label!r} not in {labels}"
    return labels.index(label)


def _row_for_code(table, code):
    # 銘柄コードは買い・売り両表とも3列目（注文日／約定日の次）。
    for row in table["rows"]:
        if len(row) > 2 and row[2]["text"].strip() == code:
            return row
    raise AssertionError(f"no row for code {code!r}")


def _strip_tags(fragment):
    return re.sub(r"<[^>]+>", "", fragment).strip()


def _element_text_by_id(page, element_id):
    m = re.search(
        rf'<[^>]*\bid="{re.escape(element_id)}"[^>]*>(.*?)</[^>]+>',
        page, re.S,
    )
    assert m, f"element id={element_id!r} not found"
    return _strip_tags(m.group(1))


def _form_block(page, form_id):
    m = re.search(
        rf'<form[^>]*id="{form_id}"[^>]*>(.*?)</form>', page, re.S
    )
    assert m, form_id
    return m.group(1)


def _submit_button_text(page, form_id):
    block = _form_block(page, form_id)
    m = re.search(
        r'<button[^>]*type="submit"[^>]*>(.*?)</button>', block, re.S
    )
    assert m, f"submit button not found in form {form_id!r}"
    return _strip_tags(m.group(1))


def _tab_labels(page):
    return [
        _strip_tags(m)
        for m in re.findall(
            r'<button[^>]*class="tab[^"]*"[^>]*>(.*?)</button>',
            page, re.S,
        )
    ]


def _page(client):
    r = client.get(NEW_PAGE)
    assert r.status_code == 200, r.text[:400]
    return r.text


# ------------------------------------------------------------ seeding


def _seed_broker(db, name):
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s) ON CONFLICT DO NOTHING",
        (name,),
    )
    db.commit()


def _seed_buy(db, code, broker, executed_date="2026-01-10",
              order_date="2026-01-05"):
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " executed_shares, order_start_date, executed_date, status,"
        " account_type, broker)"
        " VALUES (%s, '銘柄甲', 1000, 100, 100, %s, %s, '約定済',"
        " '特定', %s)",
        (code, order_date, executed_date, broker),
    )
    db.commit()


def _seed_sale(db, code, broker, order_date="2026-01-05",
               executed_date="2026-01-10"):
    db.execute(
        "INSERT INTO sales(code, name, sell_price, sell_shares,"
        " executed_shares, order_start_date, executed_date,"
        " account_type, broker, profit, status)"
        " VALUES (%s, '銘柄甲', 1200, 100, 100, %s, %s,"
        " '特定', %s, 20000, '約定済')",
        (code, order_date, executed_date, broker),
    )
    db.commit()


def _seed_brokers(db):
    for name in (BROKER_A, BROKER_B, BROKER_C):
        _seed_broker(db, name)


# ソート確認用: 初期順（買いは約定日降順、売りは注文日降順）と
# 証券会社の昇順が食い違う並びにする。証券会社なし（空欄）は
# 文字列列の既存の流儀どおり先頭に来る想定。
_BUY_SORT_SEED = [
    ("8001", BROKER_B, "2026-02-01"),
    ("8002", BROKER_A, "2026-01-15"),
    ("8003", BROKER_C, "2026-03-01"),
    ("8004", None, "2026-04-01"),
]
_BUY_BROKER_ASC = ["8004", "8002", "8001", "8003"]
_BUY_BROKER_DESC = ["8003", "8001", "8002", "8004"]

_SALE_SORT_SEED = [
    ("9001", BROKER_B, "2026-02-10"),
    ("9002", BROKER_A, "2026-01-10"),
    ("9003", BROKER_C, "2026-03-01"),
    ("9004", None, "2026-04-01"),
]
_SALE_BROKER_ASC = ["9004", "9002", "9001", "9003"]
_SALE_BROKER_DESC = ["9003", "9001", "9002", "9004"]


def _seed_sort_buys(db):
    _seed_brokers(db)
    for code, broker, date in _BUY_SORT_SEED:
        _seed_buy(db, code, broker, executed_date=date, order_date=date)


def _seed_sort_sales(db):
    _seed_brokers(db)
    for code, broker, date in _SALE_SORT_SEED:
        _seed_sale(db, code, broker, order_date=date, executed_date=date)


def _broker_sort_key(client, db, table_id):
    """証券会社列の data-sort 属性（sort キー）をページから読む。"""
    table = _table_by_id(_page(client), table_id)
    header = table["headers"][_header_index(table, "証券会社")]
    key = header["attrs"].get("data-sort")
    assert key, f"{table_id} の証券会社列に data-sort がありません"
    return key


def _fragment_codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


# ------------------------------------------------- 1. パスと画面名


def test_new_page_path_returns_200(client, db):
    r = client.get(NEW_PAGE)
    assert r.status_code == 200, r.text[:400]


def test_old_page_path_is_not_found(client, db):
    r = client.get(OLD_PAGE)
    assert r.status_code == 404, (
        f"旧パス {OLD_PAGE} は残さない（got {r.status_code}）"
    )


def test_sidebar_link_uses_new_path_and_label(client, db):
    page = _page(client)
    m = re.search(r'<nav id="sidebar">(.*?)</nav>', page, re.S)
    assert m, "sidebar nav not found"
    sidebar = m.group(1)
    assert f'href="{NEW_PAGE}"' in sidebar
    assert "注文と株式イベント" in sidebar
    assert f'href="{OLD_PAGE}"' not in sidebar
    assert "取引履歴" not in sidebar


# ------------------------------------------------- 3. 3ビュー並列


def test_tabs_are_buy_sell_and_stock_events(client, db):
    labels = _tab_labels(_page(client))
    for expected in ("買い注文", "売り注文", "株式イベント"):
        assert expected in labels, f"タブ {expected!r} not in {labels}"
    for gone in ("売買", "購入履歴", "売却履歴"):
        assert gone not in labels, (
            f"旧タブ {gone!r} は無くなるはず（tabs={labels}）"
        )


def test_page_has_no_buy_sell_history_labels(client, db):
    page = _page(client)
    assert "購入履歴" not in page
    assert "売却履歴" not in page


# --------------------------------------- 4. 証券会社列（位置・ソート可）


@pytest.mark.parametrize(
    "table_id,price_label",
    [("buys", "買い単価"), ("sales", "売り単価")],
)
def test_broker_column_position_and_sortable(client, db, table_id,
                                             price_label):
    table = _table_by_id(_page(client), table_id)
    labels = _header_labels(table)
    broker_idx = _header_index(table, "証券会社")
    # 列順: …約定状態／口座／証券会社／買い単価（売り単価）…
    assert labels[broker_idx - 1] == "口座", labels
    assert labels[broker_idx + 1] == price_label, labels
    assert labels[broker_idx - 2] == "約定状態", labels
    header = table["headers"][broker_idx]
    classes = header["attrs"].get("class", "").split()
    assert "sortable" in classes, header["attrs"]
    assert header["attrs"].get("data-type") == "str", header["attrs"]
    assert header["attrs"].get("data-sort"), (
        "証券会社列も他の列と同様に data-sort（sort キー）を持つはず"
    )


def test_buy_row_shows_broker_name(client, db):
    _seed_brokers(db)
    _seed_buy(db, "8001", BROKER_B)
    table = _table_by_id(_page(client), "buys")
    idx = _header_index(table, "証券会社")
    row = _row_for_code(table, "8001")
    assert len(row) > idx
    assert row[idx]["text"].strip() == BROKER_B


def test_sale_row_shows_broker_name(client, db):
    _seed_brokers(db)
    _seed_sale(db, "9001", BROKER_C)
    table = _table_by_id(_page(client), "sales")
    idx = _header_index(table, "証券会社")
    row = _row_for_code(table, "9001")
    assert len(row) > idx
    assert row[idx]["text"].strip() == BROKER_C


# ------------------------------------------------- 5. 用語統一


def test_buy_table_header_uses_kai_keiki(client, db):
    table = _table_by_id(_page(client), "buys")
    labels = _header_labels(table)
    assert "買い契機" in labels, labels
    assert "購入契機" not in labels, labels


def test_buy_form_label_uses_kai_keiki(client, db):
    block = _form_block(_page(client), "buy-form")
    text = _strip_tags(block)
    assert "買い契機" in text
    assert "購入契機" not in text


def test_buy_add_wording_is_buy_order(client, db):
    page = _page(client)
    assert _element_text_by_id(page, "buy-add-open") == "買い注文を追加"
    assert _element_text_by_id(page, "buy-add-title") == "買い注文を追加"
    assert _submit_button_text(page, "buy-form") == "買い注文を追加"


def test_sale_add_wording_is_sale_order(client, db):
    page = _page(client)
    assert _element_text_by_id(page, "sell-add-open") == "売り注文を追加"
    assert _element_text_by_id(page, "sell-add-title") == "売り注文を追加"
    assert _submit_button_text(page, "sell-form") == "売り注文を追加"


def test_empty_state_wording_for_buy_and_sale_orders(client, db):
    page = _page(client)
    assert "買い注文はまだありません。" in page
    assert "売り注文はまだありません。" in page
    assert "購入履歴はまだありません。" not in page
    assert "売却履歴はまだありません。" not in page


# --------------------------------- 2. 行フラグメントのエンドポイント


@pytest.mark.parametrize(
    "path",
    [NEW_BUY_ROWS, NEW_SALE_ROWS, NEW_EVENT_ROWS],
)
def test_new_rows_endpoints_return_200(client, db, path):
    r = client.get(path)
    assert r.status_code == 200, r.text[:400]


@pytest.mark.parametrize(
    "path",
    [OLD_BUY_ROWS, OLD_SALE_ROWS, OLD_EVENT_ROWS],
)
def test_old_rows_endpoints_are_not_found(client, db, path):
    r = client.get(path)
    assert r.status_code == 404, (
        f"旧パス {path} は残さない（got {r.status_code}）"
    )


def test_page_script_uses_new_rows_endpoints(client, db):
    page = _page(client)
    for path in (NEW_BUY_ROWS, NEW_SALE_ROWS, NEW_EVENT_ROWS):
        assert path in page, path
    for path in (OLD_BUY_ROWS, OLD_SALE_ROWS, OLD_EVENT_ROWS):
        assert path not in page, path


def test_stock_events_rows_fragment_on_new_path(client, db):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES"
        " ('7001', 'テスト甲', '東証')"
    )
    db.execute(
        "INSERT INTO holding_events(id, code, account_type, kind,"
        " source_type, event_date, broker, ratio)"
        " VALUES (101, '7001', '特定', 'ratio', 'manual',"
        " '2026-02-01', %s, 2)",
        (BROKER_A,),
    )
    db.commit()
    r = client.get(NEW_EVENT_ROWS)
    assert r.status_code == 200, r.text[:400]
    assert 'data-stock-event-del="101"' in r.text


# --------------------------------- 4. 証券会社でのサーバ側ソート


def test_buy_rows_sort_by_broker_changes_order(client, db):
    _seed_sort_buys(db)
    initial = _fragment_codes(client.get(NEW_BUY_ROWS).text)
    assert initial != _BUY_BROKER_ASC
    key = _broker_sort_key(client, db, "buys")
    asc = client.get(NEW_BUY_ROWS, params={"sort": key, "dir": "asc"})
    assert asc.status_code == 200, asc.text[:400]
    assert _fragment_codes(asc.text) == _BUY_BROKER_ASC
    desc = client.get(NEW_BUY_ROWS, params={"sort": key, "dir": "desc"})
    assert desc.status_code == 200, desc.text[:400]
    assert _fragment_codes(desc.text) == _BUY_BROKER_DESC


def test_sale_rows_sort_by_broker_changes_order(client, db):
    _seed_sort_sales(db)
    initial = _fragment_codes(client.get(NEW_SALE_ROWS).text)
    assert initial != _SALE_BROKER_ASC
    key = _broker_sort_key(client, db, "sales")
    asc = client.get(NEW_SALE_ROWS, params={"sort": key, "dir": "asc"})
    assert asc.status_code == 200, asc.text[:400]
    assert _fragment_codes(asc.text) == _SALE_BROKER_ASC
    desc = client.get(NEW_SALE_ROWS, params={"sort": key, "dir": "desc"})
    assert desc.status_code == 200, desc.text[:400]
    assert _fragment_codes(desc.text) == _SALE_BROKER_DESC


def test_buy_rows_fragment_shows_broker_names(client, db):
    _seed_sort_buys(db)
    r = client.get(NEW_BUY_ROWS)
    assert r.status_code == 200, r.text[:400]
    for name in (BROKER_A, BROKER_B, BROKER_C):
        assert name in r.text, name


def test_sale_rows_fragment_shows_broker_names(client, db):
    _seed_sort_sales(db)
    r = client.get(NEW_SALE_ROWS)
    assert r.status_code == 200, r.text[:400]
    for name in (BROKER_A, BROKER_B, BROKER_C):
        assert name in r.text, name


# --------------------------- 追加・取消・削除・訂正ダイアログの文言
# レビュー推奨1: 静的HTMLのリテラルだけでなく、JS が label と結合
# 文字列から組み立てる実行時文言の元になる文字列まで固定する。


def test_add_result_messages_use_buy_sell_order_wording(client, db):
    page = _page(client)
    assert "購入を追加" not in page
    assert "売却を追加" not in page
    assert "の買い注文を追加しました。" in page
    assert "の売り注文を追加しました。" in page


def test_dialog_labels_are_buy_sell_orders(client, db):
    page = _page(client)
    # 取消・削除・訂正の3ハンドラとも label は買い注文／売り注文。
    assert page.count("? '買い注文' : '売り注文'") == 3, page.count("? '買い注文'")
    assert "? '購入' : '売却'" not in page


def test_cancel_dialog_wording_built_from_order_label(client, db):
    page = _page(client)
    assert "label + 'の取消し'" in page
    assert "'この' + label + 'を取り消しますか？未約定分" in page
    assert "' の' + label + 'を取り消しました。'" in page
    assert "label + '注文の取消し'" not in page


def test_delete_dialog_wording_built_from_order_label(client, db):
    page = _page(client)
    assert "label + 'の削除'" in page
    assert "' の' + label + 'を削除しますか？'" in page
    assert "' の' + label + 'を削除しました。'" in page
    assert "履歴の削除" not in page
    assert "履歴を削除しますか" not in page


def test_correct_dialog_wording_built_from_order_label(client, db):
    page = _page(client)
    assert "label + 'を訂正しました。'" in page
    assert "履歴を訂正しました" not in page
