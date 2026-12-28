"""Issue #773: 注文と株式イベントでデータ追加後もフィルタ条件を維持する。

仕様:
1. 追加などの更新操作の完了後の再読み込みでは、買い・売りの
   約定状態フィルタの現在値を URL クエリ（buys_status／
   sales_status）で引き継ぎ、表示中のタブも維持する。
2. 画面の初期描画は buys_status／sales_status を受け付け、
   フィルタ select の選択値と絞り込み結果の両方に反映する。
   不正な値は絞り込みなし（行フラグメントの status と同じ扱い）。
3. フィルタの保存（Cookie 等）はしない。クエリ無しで開けば
   従来どおり初期状態（すべて）になる。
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


def test_update_flows_reload_keeping_filters_and_tab():
    html = ORDERS.read_text(encoding="utf-8")
    # 更新操作の完了後は素の再読み込みではなく、フィルタ現在値を
    # クエリに載せて再読み込みする共通経路を通る。
    assert "location.reload()" not in html
    assert "function reloadKeepingFilters(" in html
    assert "params.set('buys_status'" in html
    assert "params.set('sales_status'" in html
    # 追加（買い・売り・約定・株式イベント）・取消し・削除・訂正・
    # 株式イベント削除の全経路が共通経路を使う。
    assert html.count("reloadKeepingFilters(") >= 9
    # 株式イベントの追加・削除後は株式イベントタブのままにする。
    assert html.count("reloadKeepingFilters('stock-events')") == 2
