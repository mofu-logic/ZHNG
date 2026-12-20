"""Issue #262 単位G: 取引履歴（買い・売り・株式イベント）の
ソートのサーバ側化と件数表示の共通仕様への寄せ。

仕様（合意済み）:
1. 売買タブの買い表・売り表と株式イベント表について、現行の
   クライアント側ソートをサーバ側で並べ替えて部分更新で差し替える
   方式に変える。エンドポイントは画面ルート側で HTML フラグメント
   （<tr> 群）を返す形とし、先行単位（D/E/F）と形を揃える:
   GET /orders-and-stock-events/buys/rows, GET /orders-and-stock-events/sales/rows,
   GET /orders-and-stock-events/stock-events/rows。sort は列キー、dir は asc/desc。
   未指定・不正なキーは初期順（買いは約定日降順・id降順、売りは
   注文日降順・id降順、株式イベントは発生日昇順・id昇順）。
   不正な dir は asc として扱う（単位Fと同じ）。
2. ソート可能な列・並べ替えの規則は現行のまま:
   数値列は生の値（data-v と同じ規則: 買い単価・売り単価・損益は
   無ければ 0、約定株数／注文株数は約定株数が代表値で無ければ 0）、
   文字列列は表示テキスト（日付なしは「―」、メモはホバー表示と
   同じ先頭20字＋「…」への切り詰め後の文字列、約定状態は導出後の
   表示値＋取消済み）で並べ、C 照合（コードポイント順）とする。
   同値は初期順を保つ（クライアント側の安定ソートと同じ）。
3. 件数表示: 3表ともツールバー行の左端に置く前提で表の直前に置き、
   文言は標準の「データ数：〇〇件」。
4. ページ本体: 表は data-sort-mode="server" を持ち、ヘッダは
   data-sort に列キーを持つ。行フラグメントにも行ボタンが含まれ、
   ページ側はイベント委譲で受ける（部分更新後も効く）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HISTORY = REPO_ROOT / "web" / "app" / "templates" / "orders.html"

# ------------------------------------------------------------- 買い

# code, name, order, exec, avg, shares, executed, status(stored),
# account, policy, trigger, note, cancelled
_BUYS = [
    ("5001", "ガンマ", "2026-01-10", "2026-02-01", 1000, 100, 100,
     "約定済", "特定", "配当", "決算", "メモB", False),
    ("5002", "アルファ", "2026-01-05", "2026-01-15", 2000, 200, 50,
     "約定済", "NISA", "値上がり", "ニュース", "メモA", False),
    ("5003", "ベータ", None, None, 1500, 150, 0,
     "注文中", None, "優待", None, None, False),
    ("5004", "デルタ", "2026-02-01", "2026-03-01", None, 80, None,
     "約定済", "特定", None, "メモ", "メモC", True),
    ("5005", "イプシロン", "2026-01-20", "2026-01-25", 800, 120, 120,
     "約定済", "普通", "配当・優待", "決算", "メモA", False),
]

BUY_INITIAL = ["5004", "5001", "5005", "5002", "5003"]


def _seed_buys(db):
    for (code, name, od, ed, avg, shares, executed, status, acct,
         policy, trigger, note, cancelled) in _BUYS:
        db.execute(
            "INSERT INTO buy_lots(code, name, avg_price, shares,"
            " executed_shares, order_start_date, executed_date, status,"
            " account_type, trigger_note, note, cancelled_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " CASE WHEN %s THEN now() END)",
            (code, name, avg, shares, executed, od, ed, status, acct,
             trigger, note, cancelled),
        )
        if policy is not None:
            db.execute(
                "INSERT INTO stock_judgments(code, policy)"
                " VALUES (%s, %s)",
                (code, policy),
            )
    db.commit()


def _buy_codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


def _buy_rows(client, **params):
    r = client.get("/orders-and-stock-events/buys/rows", params=params)
    assert r.status_code == 200, r.text
    return _buy_codes(r.text)


def test_buy_rows_no_params_returns_initial_order(client, db):
    _seed_buys(db)
    assert _buy_rows(client) == BUY_INITIAL


def test_buy_rows_sort_code(client, db):
    _seed_buys(db)
    assert _buy_rows(client, sort="code", dir="asc") == [
        "5001", "5002", "5003", "5004", "5005"]
    assert _buy_rows(client, sort="code", dir="desc") == [
        "5005", "5004", "5003", "5002", "5001"]


def test_buy_rows_sort_name(client, db):
    _seed_buys(db)
    assert _buy_rows(client, sort="name", dir="asc") == [
        "5002", "5005", "5001", "5004", "5003"]


def test_buy_rows_sort_dates_dash_last_in_asc(client, db):
    _seed_buys(db)
    assert _buy_rows(client, sort="order_start_date", dir="asc") == [
        "5002", "5001", "5005", "5004", "5003"]
    assert _buy_rows(client, sort="executed_date", dir="asc") == [
        "5002", "5005", "5001", "5004", "5003"]
    assert _buy_rows(client, sort="executed_date", dir="desc") == [
        "5003", "5004", "5001", "5005", "5002"]


def test_buy_rows_sort_status_uses_derived_text(client, db):
    _seed_buys(db)
    # 一部約定 < 注文中 < 約定済（同値は初期順）< 約定済 取消済み。
    assert _buy_rows(client, sort="status", dir="asc") == [
        "5002", "5003", "5001", "5005", "5004"]
    assert _buy_rows(client, sort="status", dir="desc") == [
        "5004", "5001", "5005", "5003", "5002"]


def test_buy_rows_sort_account_type(client, db):
    _seed_buys(db)
    # '' < NISA < 普通 < 特定（同値の特定は初期順で 5004, 5001）。
    assert _buy_rows(client, sort="account_type", dir="asc") == [
        "5003", "5002", "5005", "5004", "5001"]


def test_buy_rows_sort_numeric_columns(client, db):
    _seed_buys(db)
    assert _buy_rows(client, sort="avg_price", dir="asc") == [
        "5004", "5005", "5001", "5003", "5002"]
    # 約定株数: 0 の 5004（NULL）と 5003 は同値で初期順（5004 が先）。
    assert _buy_rows(client, sort="executed_shares", dir="asc") == [
        "5004", "5003", "5002", "5001", "5005"]


def test_buy_rows_sort_text_columns(client, db):
    _seed_buys(db)
    assert _buy_rows(client, sort="policy", dir="asc") == [
        "5004", "5002", "5003", "5001", "5005"]
    assert _buy_rows(client, sort="trigger_note", dir="asc") == [
        "5003", "5002", "5004", "5001", "5005"]
    # メモ: '' < メモA（同値は初期順で 5005, 5002）< メモB < メモC。
    assert _buy_rows(client, sort="note", dir="asc") == [
        "5003", "5005", "5002", "5001", "5004"]


def test_buy_rows_sort_invalid_falls_back(client, db):
    _seed_buys(db)
    assert _buy_rows(client, sort="bogus", dir="asc") == BUY_INITIAL
    assert _buy_rows(client, sort="code", dir="bogus") == [
        "5001", "5002", "5003", "5004", "5005"]


def test_buy_rows_fragment_has_row_buttons(client, db):
    _seed_buys(db)
    r = client.get("/orders-and-stock-events/buys/rows")
    assert r.status_code == 200
    body = r.text.strip()
    assert body.startswith("<tr>"), body[:120]
    assert 'data-del="buys"' in body
    assert 'data-exec="buys"' in body


# ------------------------------------------------------------- 売り

# code, name, order, exec, sell, sell_shares, executed, account,
# profit, memo
_SALES = [
    ("6001", "ガンマ", "2026-02-10", "2026-02-15", 1100, 100, 100,
     "特定", 10000, "メモB"),
    ("6002", "アルファ", "2026-01-10", "2026-01-20", 900, 50, 25,
     "NISA", -5000, "メモA"),
    ("6003", "ベータ", None, None, None, 30, 0,
     None, None, None),
    ("6004", "デルタ", "2026-03-01", "2026-03-05", 700, 40, 40,
     "特定", 0, "メモA"),
]

SALE_INITIAL = ["6004", "6001", "6002", "6003"]


def _seed_sales(db):
    for (code, name, od, ed, sell, sell_shares, executed, acct,
         profit, memo) in _SALES:
        db.execute(
            "INSERT INTO sales(code, name, sell_price, sell_shares,"
            " executed_shares, order_start_date, executed_date,"
            " account_type, profit, memo, status)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '注文中')",
            (code, name, sell, sell_shares, executed, od, ed, acct,
             profit, memo),
        )
    db.commit()


def _sale_rows(client, **params):
    r = client.get("/orders-and-stock-events/sales/rows", params=params)
    assert r.status_code == 200, r.text
    return re.findall(r"quote/(\d{4})", r.text)


def test_sale_rows_no_params_returns_initial_order(client, db):
    _seed_sales(db)
    assert _sale_rows(client) == SALE_INITIAL


def test_sale_rows_sort_numeric_columns(client, db):
    _seed_sales(db)
    assert _sale_rows(client, sort="sell_price", dir="asc") == [
        "6003", "6004", "6002", "6001"]
    # 損益: -5000 < 0（NULL の 6003 と 0 の 6004 は同値で初期順）
    # < 10000。
    assert _sale_rows(client, sort="profit", dir="asc") == [
        "6002", "6004", "6003", "6001"]
    assert _sale_rows(client, sort="executed_shares", dir="asc") == [
        "6003", "6002", "6004", "6001"]


def test_sale_rows_sort_status_and_memo(client, db):
    _seed_sales(db)
    assert _sale_rows(client, sort="status", dir="asc") == [
        "6002", "6003", "6004", "6001"]
    assert _sale_rows(client, sort="memo", dir="asc") == [
        "6003", "6004", "6002", "6001"]


def test_sale_rows_sort_dates(client, db):
    _seed_sales(db)
    assert _sale_rows(client, sort="executed_date", dir="asc") == [
        "6002", "6001", "6004", "6003"]
    assert _sale_rows(client, sort="order_start_date", dir="desc") == [
        "6003", "6004", "6001", "6002"]


def test_sale_rows_sort_invalid_falls_back(client, db):
    _seed_sales(db)
    assert _sale_rows(client, sort="bogus", dir="asc") == SALE_INITIAL


def test_sale_rows_fragment_has_row_buttons(client, db):
    _seed_sales(db)
    body = client.get("/orders-and-stock-events/sales/rows").text.strip()
    assert body.startswith("<tr>"), body[:120]
    assert 'data-del="sales"' in body


# ------------------------------------------------------- 株式イベント

# 表示行の id, code, kind, source_type, event_date。
# 移管系は event_group_id を共有する対で投入し、表示は送り側の
# 1行に畳まれる（list_stock_events の実態どおり）。畳まれた行の
# 内容は「送り側キー → 受け側キー、株数」で、口座・証券会社列は
# 送り側のキーを表示する。
_EVENTS = [
    (101, "7001", "ratio", "manual", "2026-02-01"),
    (102, "7002", "transfer", "transfer", "2026-01-15"),
    (103, "7001", "other_acquisition", "manual", "2026-03-01"),
    (104, "7003", "transfer", "reprice", "2026-01-20"),
]

EVENT_INITIAL = [102, 104, 101, 103]


def _seed_events(db):
    for code, name in (("7001", "テスト甲"), ("7002", "テスト乙"),
                       ("7003", "テスト丙")):
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES"
            " (%s, %s, '東証') ON CONFLICT(code) DO NOTHING",
            (code, name),
        )

    def ev(eid, code, acct, kind, source_type, ed, broker=None,
           ratio=None, delta=None, price=None, group=None):
        db.execute(
            "INSERT INTO holding_events(id, code, account_type, kind,"
            " source_type, event_date, broker, ratio, delta_shares,"
            " price, event_group_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (eid, code, acct, kind, source_type, ed, broker, ratio,
             delta, price, group),
        )

    ev(101, "7001", "特定", "ratio", "manual", "2026-02-01",
       broker="A証券", ratio=2)
    # 移管（対）: 特定／A証券 → NISA／B証券、10株。
    ev(102, "7002", "特定", "transfer", "transfer", "2026-01-15",
       broker="A証券", delta=-10, group="g2")
    ev(202, "7002", "NISA", "transfer", "transfer", "2026-01-15",
       broker="B証券", delta=10, group="g2")
    ev(103, "7001", "特定", "other_acquisition", "manual",
       "2026-03-01", broker="A証券", delta=10, price=500)
    # 単価付け替え（対）: 普通 → 特定／C証券、5株、単価 300円。
    ev(104, "7003", "普通", "transfer", "reprice", "2026-01-20",
       delta=-5, group="g4")
    ev(204, "7003", "特定", "transfer", "reprice", "2026-01-20",
       broker="C証券", delta=5, price=300, group="g4")
    db.commit()


def _event_rows(client, **params):
    r = client.get("/orders-and-stock-events/stock-events/rows", params=params)
    assert r.status_code == 200, r.text
    return [int(x) for x in re.findall(
        r'data-stock-event-del="(\d+)"', r.text)]


def test_event_rows_no_params_returns_initial_order(client, db):
    _seed_events(db)
    assert _event_rows(client) == EVENT_INITIAL


def test_event_rows_sort_event_date_desc(client, db):
    _seed_events(db)
    assert _event_rows(client, sort="event_date", dir="desc") == [
        103, 101, 104, 102]


def test_event_rows_sort_kind_label(client, db):
    _seed_events(db)
    # その他の取得 < 分割・併合 < 単価付け替え < 移管（表示名の
    # コードポイント順）。
    assert _event_rows(client, sort="kind", dir="asc") == [
        103, 101, 104, 102]


def test_event_rows_sort_stock_and_account(client, db):
    _seed_events(db)
    assert _event_rows(client, sort="stock", dir="asc") == [
        101, 103, 102, 104]
    # 普通 < 特定／A証券（移管系は送り側のキー。同値は初期順）。
    assert _event_rows(client, sort="account", dir="asc") == [
        104, 102, 101, 103]


def test_event_rows_sort_content(client, db):
    _seed_events(db)
    # '10株、単価 500円' < '×2' < '普通 → …' < '特定／A証券 → …'。
    assert _event_rows(client, sort="content", dir="asc") == [
        103, 101, 104, 102]


def test_event_rows_sort_invalid_falls_back(client, db):
    _seed_events(db)
    assert _event_rows(client, sort="bogus", dir="asc") == EVENT_INITIAL
    assert _event_rows(client, sort="event_date", dir="bogus") == \
        EVENT_INITIAL


def test_event_rows_fragment_has_delete_button(client, db):
    _seed_events(db)
    body = client.get("/orders-and-stock-events/stock-events/rows").text.strip()
    assert body.startswith("<tr>"), body[:120]
    assert 'data-stock-event-del="101"' in body


# ---------------------------------------------------------- ページ本体

def test_page_counts_are_standard_wording(client, db):
    _seed_buys(db)
    _seed_sales(db)
    _seed_events(db)
    page = client.get("/orders-and-stock-events").text
    assert 'id="buys-count"' in page
    assert 'id="sales-count"' in page
    assert 'id="stock-events-count"' in page
    assert "データ数：5件" in page
    assert "データ数：4件" in page


def test_page_initial_orders(client, db):
    _seed_buys(db)
    _seed_sales(db)
    page = client.get("/orders-and-stock-events").text
    buy_section = page[page.index('id="buys"'):page.index('id="sales"')]
    assert _buy_codes(buy_section) == BUY_INITIAL
    sale_section = page[page.index('id="sales"'):]
    assert re.findall(r"quote/(\d{4})", sale_section)[:4] == SALE_INITIAL


def test_page_tables_mark_server_sort_with_column_keys(client, db):
    _seed_buys(db)
    page = client.get("/orders-and-stock-events").text
    assert page.count('data-sort-mode="server"') == 3
    for key in ("order_start_date", "executed_date", "code", "name",
                "status", "account_type", "avg_price",
                "executed_shares", "policy", "trigger_note", "note",
                "sell_price", "profit", "memo",
                "event_date", "kind", "stock", "account", "content"):
        assert f'data-sort="{key}"' in page, key


def test_page_script_uses_rows_endpoints_and_delegation():
    src = HISTORY.read_text(encoding="utf-8")
    assert "/orders-and-stock-events/buys/rows" in src
    assert "/orders-and-stock-events/sales/rows" in src
    assert "/orders-and-stock-events/stock-events/rows" in src
    # 部分更新で行が差し替わっても行ボタンが効くよう委譲で受ける。
    assert "closest('[data-cancel]')" in src
    assert "closest('[data-del]')" in src
    assert "closest('[data-exec]')" in src
    assert "closest('[data-correct]')" in src
    assert "closest('[data-stock-event-del]')" in src
