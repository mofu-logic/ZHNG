"""注文と株式イベント画面: 約定状態フィルタ。

仕様:
1. 買い注文タブ・売り注文タブそれぞれに、約定状態
   （注文中／一部約定／約定済、config.TRADE_STATUSES）の
   フィルタ select（すべて＋3種）を置く。既存フィルタの
   パターン（candidates.html の .filters、select「すべて」）
   に合わせる。
2. 絞り込みはサーバ側（ADR-008）。行フラグメント
   /orders-and-stock-events/buys/rows と /sales/rows が
   status クエリを受け付け、導出後の約定状態
   （derive_trade_status と同じ規則。取消済みは状態に
   含めず、導出状態で判定）で WHERE 絞り込みする。
   ソートと併用可。部分更新（tbody差し替え、件数更新）
   で、フィルタ変更時に再取得する。
3. 不正な status 値は絞り込みなしとして扱う（既存ソートの
   不正キー扱いに合わせる）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ORDERS = REPO_ROOT / "web" / "app" / "templates" / "orders.html"

# code, shares(注文), executed, status(保存値), cancelled
# 導出状態: 5001 約定済 / 5002 一部約定 / 5003 注文中 /
# 5004 約定済（旧データ・取消済み）/ 5005 約定済（超過）/
# 5006 注文中（旧データ）/ 5007 一部約定（旧データ）/
# 5008 注文中（取消済み）
_BUYS = [
    ("5001", 100, 100, "約定済", False),
    ("5002", 200, 50, "約定済", False),
    ("5003", 150, 0, "約定済", False),
    ("5004", 80, None, "約定済", True),
    ("5005", 100, 120, "注文中", False),
    ("5006", 100, None, "注文中", False),
    ("5007", 100, None, "一部約定", False),
    ("5008", 100, 0, "注文中", True),
]


def _seed_buys(db):
    for code, shares, executed, status, cancelled in _BUYS:
        db.execute(
            "INSERT INTO buy_lots(code, name, shares, executed_shares,"
            " status, cancelled_at)"
            " VALUES (%s, %s, %s, %s, %s,"
            " CASE WHEN %s THEN '2026-01-01'::timestamptz END)",
            (code, "テスト" + code, shares, executed, status, cancelled),
        )
    db.commit()


def _buy_rows(client, **params):
    r = client.get("/orders-and-stock-events/buys/rows", params=params)
    assert r.status_code == 200, r.text
    return re.findall(r"quote/(\d{4})", r.text)


# code, sell_shares(注文), executed, status(保存値), cancelled
# 導出状態: 6001 約定済 / 6002 一部約定 / 6003 注文中 /
# 6004 一部約定（取消済み）/ 6005 注文中（旧データ）
_SALES = [
    ("6001", 100, 100, "注文中", False),
    ("6002", 50, 25, "約定済", False),
    ("6003", 30, 0, "約定済", False),
    ("6004", 40, 10, "注文中", True),
    ("6005", 40, None, "注文中", False),
]


def _seed_sales(db):
    for code, sell_shares, executed, status, cancelled in _SALES:
        db.execute(
            "INSERT INTO sales(code, name, sell_shares,"
            " executed_shares, status, cancelled_at)"
            " VALUES (%s, %s, %s, %s, %s,"
            " CASE WHEN %s THEN '2026-01-01'::timestamptz END)",
            (code, "テスト" + code, sell_shares, executed, status,
             cancelled),
        )
    db.commit()


def _sale_rows(client, **params):
    r = client.get("/orders-and-stock-events/sales/rows", params=params)
    assert r.status_code == 200, r.text
    return re.findall(r"quote/(\d{4})", r.text)


# ------------------------------------------------------------- 買い

def test_buy_rows_filter_by_derived_status(client, db):
    _seed_buys(db)
    assert sorted(_buy_rows(client, status="注文中")) == [
        "5003", "5006", "5008"]
    assert sorted(_buy_rows(client, status="一部約定")) == [
        "5002", "5007"]
    # 取消済みの 5004 も導出状態（約定済）で含まれる。
    assert sorted(_buy_rows(client, status="約定済")) == [
        "5001", "5004", "5005"]


def test_buy_rows_filter_combines_with_sort(client, db):
    _seed_buys(db)
    assert _buy_rows(client, status="約定済", sort="code",
                     dir="desc") == ["5005", "5004", "5001"]


def test_buy_rows_filter_invalid_status_means_no_filter(client, db):
    _seed_buys(db)
    assert sorted(_buy_rows(client, status="bogus")) == [
        code for code, *_ in _BUYS]
    assert sorted(_buy_rows(client, status="")) == [
        code for code, *_ in _BUYS]
    # 「取消済み」は約定状態ではないので絞り込みなし。
    assert sorted(_buy_rows(client, status="取消済み")) == [
        code for code, *_ in _BUYS]


# ------------------------------------------------------------- 売り

def test_sale_rows_filter_by_derived_status(client, db):
    _seed_sales(db)
    assert sorted(_sale_rows(client, status="注文中")) == [
        "6003", "6005"]
    # 取消済みの 6004 も導出状態（一部約定）で含まれる。
    assert sorted(_sale_rows(client, status="一部約定")) == [
        "6002", "6004"]
    assert _sale_rows(client, status="約定済") == ["6001"]


def test_sale_rows_filter_combines_with_sort(client, db):
    _seed_sales(db)
    assert _sale_rows(client, status="注文中", sort="code",
                      dir="desc") == ["6005", "6003"]


def test_sale_rows_filter_invalid_status_means_no_filter(client, db):
    _seed_sales(db)
    assert sorted(_sale_rows(client, status="bogus")) == [
        code for code, *_ in _SALES]


# ------------------------------------------------------------- 画面

def test_page_has_status_filter_selects(client, db):
    _seed_buys(db)
    _seed_sales(db)
    r = client.get("/orders-and-stock-events")
    assert r.status_code == 200, r.text
    for select_id in ("buys-status-filter", "sales-status-filter"):
        m = re.search(
            r'<select[^>]*id="' + select_id + r'"[^>]*>(.*?)</select>',
            r.text, re.S)
        assert m, select_id
        options = re.findall(r"<option[^>]*>([^<]*)</option>", m.group(1))
        assert options == ["すべて", "注文中", "一部約定", "約定済"], (
            select_id, options)
    # 既存フィルタのパターン（.filters）に合わせる。
    assert r.text.count('class="filters"') >= 2


def test_page_wires_filter_to_rows_refresh():
    html = ORDERS.read_text(encoding="utf-8")
    # フィルタ変更で status を付けて行フラグメントを再取得する
    # 配線がある（tbody差し替え・件数更新は既存の refresh 経路）。
    assert "buys-status-filter" in html
    assert "sales-status-filter" in html
    assert "params.set('status'" in html
