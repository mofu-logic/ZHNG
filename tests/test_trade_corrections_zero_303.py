"""Issue #303: 訂正で約定を0に戻す往復と、約定のない取引への訂正拒否。

仕様（Issue #303、2026-12-07 ろじさん確認の訂正の役割に基づく）:

1. 売りの往復: 約定のある売りを訂正で約定株数0に戻すと、sales 行は
   未約定の姿に戻る: profit は NULL、buy_price は NULL、
   executed_date は NULL。売り単価（sales.sell_price）は注文時の
   単価のまま保持される（訂正で送った単価0で上書きしない）。
2. 買いの往復: 約定のある買いを訂正で約定株数0に戻すと、
   buy_lots 行の executed_date は NULL に戻り、単価
   （buy_lots.avg_price）は注文時の単価のまま保持される。
3. 約定日なしの訂正: executed_shares=0 の訂正では executed_date に
   None（なし）を送れる（プレビュー・適用とも）。現行の
   CorrectionIn は executed_date 必須のため送れない。
4. 約定0件の取引への訂正の拒否: 実効約定合計が0の取引（注文中で
   約定なし、および訂正で0に戻した取引）への訂正は、プレビュー・
   適用の共通経路で「約定のない取引は訂正できません」として
   422 で拒否される。
5. 約定が残る訂正（0でない株数への訂正）で profit／buy_price／
   executed_date が従来どおり再計算されることは、既存の
   tests/test_trade_corrections_130b.py（売り単価・株数・日付の
   訂正テスト群）が担保済みのため、ここでは重複を作らない。

シードと検証の流儀は tests/test_trade_corrections_130b.py に合わせ、
ヘルパーは同モジュールから import する（review テストと同じ形）。

Red の確認（想定）: 現行実装では executed_date=None の訂正が
422（バリデーション）になり、仮に日付あり・単価0で0へ戻しても
profit／buy_price／executed_date が残り sell_price／avg_price が
0で上書きされるため、往復テストは失敗する。0に戻した取引への
再訂正も現行では拒否されない。約定なし取引への拒否そのものは
現行でも一部通るガード（詳細文言と売り・プレビューの網羅が新規）。
"""
import pytest

from test_trade_corrections_130b import (
    _buy,
    _buy_row,
    _correct_buy,
    _correct_sale,
    _corrections,
    _filled_buy,
    _holding,
    _preview_buy,
    _preview_sale,
    _sale,
    _sale_row,
    _seed_stock,
    d,
)

NO_EXECUTION_MESSAGE = "約定のない取引は訂正できません"


def _detail(r):
    """422 の detail を文字列で返す（検証エラー形式でも落ちない）。"""
    try:
        detail = r.json().get("detail")
    except ValueError:
        return ""
    return detail if isinstance(detail, str) else str(detail)


def _zero_body(price=0):
    """約定を0に戻す訂正リクエスト（約定日なし・単価0）。"""
    return {"executed_date": None, "executed_shares": 0, "price": price}


def _apply_zero_buy(client, lot_id, price=0):
    return client.post(
        f"/api/v1/buys/{lot_id}/corrections", json=_zero_body(price))


def _apply_zero_sale(client, sale_id, price=0):
    return client.post(
        f"/api/v1/sales/{sale_id}/corrections", json=_zero_body(price))


def _preview_zero_buy(client, lot_id, price=0):
    return client.post(
        f"/api/v1/buys/{lot_id}/correction-preview",
        json=_zero_body(price))


def _preview_zero_sale(client, sale_id, price=0):
    return client.post(
        f"/api/v1/sales/{sale_id}/correction-preview",
        json=_zero_body(price))


def _filled_sale(client, *, buy_price=800, sell_price=1900, shares=10,
                 on=-10):
    """買い 100株@800 → 売り約定（登録時に損益が確定する）。"""
    _filled_buy(client, shares=100, price=buy_price, on=-30)
    return _sale(
        client, buy_price=None, sell_price=sell_price,
        executed_shares=shares, executed_date=d(on).isoformat())


# ------------------------------------------------- 1. 売りの往復（#303）


def test_sale_correction_to_zero_clears_profit_and_date_keeps_price(
        client, db):
    _seed_stock(db)
    sale = _filled_sale(client)
    row = _sale_row(db, sale["id"])
    # 前提: 約定により損益・取得単価・約定日が入っている。
    assert row["executed_shares"] == 10
    assert float(row["profit"]) == pytest.approx((1900 - 800) * 10)
    assert float(row["buy_price"]) == pytest.approx(800.0)
    assert row["executed_date"] == d(-10)
    assert float(row["sell_price"]) == pytest.approx(1900.0)
    assert _holding(db)["shares"] == 90

    r = _apply_zero_sale(client, sale["id"])
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale["id"])
    assert row["executed_shares"] == 0
    # 未約定の姿: 損益・取得単価・約定日は NULL に戻る。
    assert row["profit"] is None
    assert row["buy_price"] is None
    assert row["executed_date"] is None
    # 売り単価は注文時の単価のまま（訂正の単価0で上書きしない）。
    assert float(row["sell_price"]) == pytest.approx(1900.0)
    # 保有は売り前の株数に戻る。
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == pytest.approx(800.0)


# ------------------------------------------------- 2. 買いの往復（#303）


def test_buy_correction_to_zero_clears_date_keeps_order_price(
        client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    row = _buy_row(db, lot["id"])
    assert row["executed_shares"] == 100
    assert row["executed_date"] == d(-20)
    assert float(row["avg_price"]) == pytest.approx(1000.0)

    r = _apply_zero_buy(client, lot["id"])
    assert r.status_code == 204, r.text

    row = _buy_row(db, lot["id"])
    assert row["executed_shares"] == 0
    # 約定日は元の「なし」に戻る。
    assert row["executed_date"] is None
    # 単価は注文時の単価のまま（訂正の単価0で上書きしない）。
    assert float(row["avg_price"]) == pytest.approx(1000.0)
    # 保有は無くなる（行が無いか、0株）。
    holding = _holding(db)
    assert holding is None or holding["shares"] == 0


# --------------------------------------- 3. 約定日なし（None）の訂正


def test_buy_correction_preview_to_zero_accepts_no_date(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)

    r = _preview_zero_buy(client, lot["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 100
    assert body["shares_after"] == 0

    # プレビューは状態を変更しない。
    assert _corrections(db) == []
    row = _buy_row(db, lot["id"])
    assert row["executed_shares"] == 100
    assert row["executed_date"] == d(-20)


def test_sale_correction_preview_to_zero_accepts_no_date(client, db):
    _seed_stock(db)
    sale = _filled_sale(client)

    r = _preview_zero_sale(client, sale["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 90
    assert body["shares_after"] == 100

    # プレビューは状態を変更しない。
    assert _corrections(db) == []
    row = _sale_row(db, sale["id"])
    assert row["executed_shares"] == 10
    assert float(row["profit"]) == pytest.approx((1900 - 800) * 10)


# --------------------------------- 4. 約定のない取引への訂正の拒否


def test_buy_correction_rejected_without_executions(client, db):
    _seed_stock(db)
    lot = _buy(client)  # 注文中: 約定なし（実効約定合計0）

    r = _preview_buy(client, lot["id"], d(-5), 10, 1000)
    assert r.status_code == 422, r.text
    assert NO_EXECUTION_MESSAGE in _detail(r)

    r = _correct_buy(client, lot["id"], d(-5), 10, 1000)
    assert r.status_code == 422, r.text
    assert NO_EXECUTION_MESSAGE in _detail(r)
    # 拒否された訂正は約定イベントを作らない。
    assert _corrections(db) == []
    assert _buy_row(db, lot["id"])["executed_shares"] == 0


def test_sale_correction_rejected_without_executions(client, db):
    _seed_stock(db)
    _filled_buy(client, shares=100, price=800, on=-30)
    sale = _sale(client, buy_price=None)  # 注文中: 約定なし

    r = _preview_sale(client, sale["id"], d(-5), 10, 1200)
    assert r.status_code == 422, r.text
    assert NO_EXECUTION_MESSAGE in _detail(r)

    r = _correct_sale(client, sale["id"], d(-5), 10, 1200)
    assert r.status_code == 422, r.text
    assert NO_EXECUTION_MESSAGE in _detail(r)
    assert _corrections(db) == []
    assert _sale_row(db, sale["id"])["executed_shares"] == 0


def test_buy_correction_rejected_after_zeroed(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)

    # 訂正で0に戻すと、その取引は実効約定合計0になる。
    r = _apply_zero_buy(client, lot["id"])
    assert r.status_code == 204, r.text
    assert _buy_row(db, lot["id"])["executed_shares"] == 0

    # 実効約定合計0の取引への再訂正は、共通経路で拒否される。
    r = _preview_buy(client, lot["id"], d(-5), 10, 1000)
    assert r.status_code == 422, r.text
    assert NO_EXECUTION_MESSAGE in _detail(r)

    r = _correct_buy(client, lot["id"], d(-5), 10, 1000)
    assert r.status_code == 422, r.text
    assert NO_EXECUTION_MESSAGE in _detail(r)
    # 0に戻した訂正1件だけが残り、拒否分は積まれない。
    assert len(_corrections(db)) == 1
    assert _buy_row(db, lot["id"])["executed_shares"] == 0


def test_sale_correction_rejected_after_zeroed(client, db):
    _seed_stock(db)
    sale = _filled_sale(client)

    r = _apply_zero_sale(client, sale["id"])
    assert r.status_code == 204, r.text
    assert _sale_row(db, sale["id"])["executed_shares"] == 0

    r = _preview_sale(client, sale["id"], d(-5), 10, 1900)
    assert r.status_code == 422, r.text
    assert NO_EXECUTION_MESSAGE in _detail(r)

    r = _correct_sale(client, sale["id"], d(-5), 10, 1900)
    assert r.status_code == 422, r.text
    assert NO_EXECUTION_MESSAGE in _detail(r)
    assert len(_corrections(db)) == 1
    row = _sale_row(db, sale["id"])
    assert row["executed_shares"] == 0
    assert row["profit"] is None
