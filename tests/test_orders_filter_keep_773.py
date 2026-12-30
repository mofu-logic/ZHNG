"""Issue #773: 注文と株式イベントでデータ追加後もフィルタ条件を維持する。

仕様:
1. 追加などの更新操作の完了後は再読み込みせずその場で表を
   差し替え（#832）、買い・売りの約定状態フィルタと表示中の
   タブを維持する。URL クエリ（buys_status／sales_status）での
   初期反映は従来どおり。
2. 画面の初期描画は buys_status／sales_status を受け付け、
   フィルタ select の選択値と絞り込み結果の両方に反映する。
   不正な値は絞り込みなし（行フラグメントの status と同じ扱い）。
3. フィルタは表ごとに保存し、クエリ無しで開けば保存値で
   復元する（#910。全フィルタ値保持）。保存・復元の検証は
   test_filter_save_all_910.py が受け持つ。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ORDERS = REPO_ROOT / "web" / "app" / "templates" / "orders.html"


def _seed(db):
    # 買い: 5001 約定済 / 5002 注文中。売り: 6001 約定済 / 6002 注文中。
    db.execute(
        "INSERT INTO buy_lots(code, name, shares, executed_shares,"
        " status, cancelled_at) VALUES"
        " ('5001', 'テスト5001', 100, 100, '約定済', NULL),"
        " ('5002', 'テスト5002', 100, 0, '注文中', NULL)")
    db.execute(
        "INSERT INTO sales(code, name, sell_shares, executed_shares,"
        " status, cancelled_at) VALUES"
        " ('6001', 'テスト6001', 100, 100, '約定済', NULL),"
        " ('6002', 'テスト6002', 100, 0, '注文中', NULL)")
    db.commit()


def _selected_option(page, select_id):
    m = re.search(
        r'<select[^>]*id="' + select_id + r'"[^>]*>(.*?)</select>',
        page, re.S)
    assert m, select_id
    selected = re.findall(
        r'<option[^>]*\bselected\b[^>]*>([^<]*)</option>', m.group(1))
    return selected


def test_page_applies_filter_query_to_selects_and_rows(client, db):
    _seed(db)
    r = client.get("/orders-and-stock-events",
                   params={"buys_status": "注文中",
                           "sales_status": "約定済"})
    assert r.status_code == 200, r.text
    assert _selected_option(r.text, "buys-status-filter") == ["注文中"]
    assert _selected_option(r.text, "sales-status-filter") == ["約定済"]
    codes = re.findall(r"quote/(\d{4})", r.text)
    assert "5002" in codes and "5001" not in codes
    assert "6001" in codes and "6002" not in codes
    assert 'id="buys-count">データ数：1件' in r.text
    assert 'id="sales-count">データ数：1件' in r.text


def test_page_invalid_filter_query_means_no_filter(client, db):
    _seed(db)
    r = client.get("/orders-and-stock-events",
                   params={"buys_status": "bogus",
                           "sales_status": "取消済み"})
    assert r.status_code == 200, r.text
    assert _selected_option(r.text, "buys-status-filter") == []
    assert _selected_option(r.text, "sales-status-filter") == []
    codes = re.findall(r"quote/(\d{4})", r.text)
    for code in ("5001", "5002", "6001", "6002"):
        assert code in codes


def test_page_without_filter_query_is_initial_state(client, db):
    _seed(db)
    r = client.get("/orders-and-stock-events")
    assert r.status_code == 200, r.text
    assert _selected_option(r.text, "buys-status-filter") == []
    assert _selected_option(r.text, "sales-status-filter") == []
    assert 'id="buys-count">データ数：2件' in r.text
    assert 'id="sales-count">データ数：2件' in r.text


def test_update_flows_refresh_keeping_filters_and_tab():
    html = ORDERS.read_text(encoding="utf-8")
    # 更新操作の完了後は再読み込みせず、3表の行をその場で
    # 差し替える共通経路を通る（#832）。フィルタとタブは
    # その場更新なら自然に保たれる。
    assert "location.reload()" not in html
    assert "async function refreshOrders(" in html
    # 追加（買い・売り・約定・株式イベント）・取消し・削除・訂正・
    # 株式イベント削除の全経路が共通経路を使う。
    assert html.count("refreshOrders(") >= 9
    # 株式イベントの追加・削除後は株式イベントタブのままにする。
    assert html.count("refreshOrders('stock-events')") == 2
