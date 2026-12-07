"""Issue #130 分割PR 130b レビュー要対応（F1〜F4）の回帰テスト。

F1: 旧方式のみの取引でもプレビューが変換後の状態をメモリ上で
    合成して前後値を返し（状態は変更しない）、画面に訂正ボタンが
    出る。適用は従来どおり変換を経由する。
F2: 損益再計算の平均取得単価は、導出の処理順（日付、同日内は
    記録順）でその売りイベントより前に処理されるイベントだけ
    から得る。同日に売りの後へ記録された買いは平均に入らない。
F3: 取消済みの取引はプレビュー・適用とも 422 で拒否する
    （画面の訂正可否と揃える）。
F4: 複数約定の取引で、訂正ダイアログの初期値は約定日・単価が
    primary イベントの実効値、株数が取引全体の合計になる。
"""
import re

import pytest

from test_trade_corrections_130b import (
    _add_buy_execution,
    _add_sale_execution,
    _buy,
    _buy_row,
    _correct_buy,
    _correct_sale,
    _filled_buy,
    _holding,
    _legacy_buy,
    _legacy_sale,
    _preview_buy,
    _preview_sale,
    _sale,
    _sale_row,
    _seed_stock,
    d,
)


def _correct_button(html, kind, code_marker=None):
    m = re.search(rf'<button[^>]*data-correct="{kind}"[^>]*>訂正</button>', html)
    return m.group(0) if m else None


# ---------------------------------------------------------------- F1


def test_f1_legacy_buy_preview_returns_before_after_without_changes(
        client, db):
    lot_id, legacy_event_id = _legacy_buy(db)

    r = _preview_buy(client, lot_id, d(-20), 100, 500)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 100
    assert body["shares_after"] == 100
    assert body["avg_before"] == pytest.approx(1000.0)
    assert body["avg_after"] == pytest.approx(500.0)
    assert body["crosses_baseline_on"] is None

    # プレビューは変換も訂正も永続化しない。
    events = db.execute(
        "SELECT * FROM holding_events ORDER BY id").fetchall()
    assert all(e["event_date"] is None for e in events)
    assert _holding(db)["shares"] == 100

    # そのまま適用すると従来どおり変換を経由して訂正できる。
    r = _correct_buy(client, lot_id, d(-20), 100, 500)
    assert r.status_code == 204, r.text
    converted = [e for e in db.execute(
        "SELECT * FROM holding_events ORDER BY id").fetchall()
        if e["id"] == legacy_event_id]
    assert converted[0]["event_date"] == d(-20)
    assert float(_buy_row(db, lot_id)["avg_price"]) == pytest.approx(500.0)


def test_f1_legacy_sale_preview_returns_before_after(client, db):
    _legacy_buy(db, avg_price=800)
    sale_id, _ = _legacy_sale(db)

    r = _preview_sale(client, sale_id, d(-10), 40, 1500)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 60
    assert body["shares_after"] == 60
    assert body["avg_before"] == pytest.approx(800.0)
    assert body["avg_after"] == pytest.approx(800.0)
    events = db.execute(
        "SELECT * FROM holding_events ORDER BY id").fetchall()
    assert all(e["event_date"] is None for e in events)


def test_f1_legacy_preview_still_validates(client, db):
    lot_id, _ = _legacy_buy(db)

    r = _preview_buy(client, lot_id, d(-20), 101, 500)
    assert r.status_code == 422, r.text
    r = _preview_buy(client, lot_id, d(1), 100, 500)
    assert r.status_code == 422, r.text


def test_f1_legacy_preview_with_starting_holding(client, db):
    # 保有がある状態から始まる旧方式チェーン: 変換時に先頭へ
    # 置かれる開始基点もメモリ上で合成される。
    _seed_stock(db)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('9999', '特定', NULL, 800, 100)")
    lot = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, broker, executed_shares, executed_date)"
        " VALUES ('9999', 'テスト銘柄', 1000, 100, '約定済', '特定',"
        " NULL, 100, %s) RETURNING *", (d(-20),)).fetchone()
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, shares_before,"
        " shares_after, avg_price_before, avg_price_after)"
        " VALUES ('9999', '特定', NULL, 'buy', 'buy_lot', %s, 100,"
        " 100, 200, 800, 900)", (lot["id"],))
    db.execute(
        "UPDATE holdings SET shares = 200, avg_price = 900"
        " WHERE code = '9999'")
    db.commit()

    r = _preview_buy(client, lot["id"], d(-20), 100, 500)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 200
    assert body["avg_before"] == pytest.approx(900.0)
    # (100×800 + 100×500) / 200
    assert body["avg_after"] == pytest.approx(650.0)


def test_f1_history_shows_button_and_defaults_on_legacy_rows(client, db):
    lot_id, _ = _legacy_buy(db)

    html = client.get("/orders-and-stock-events").text
    button = _correct_button(html, "buys")
    assert button is not None
    assert f'data-date="{d(-20).isoformat()}"' in button
    assert 'data-shares="100"' in button
    assert 'data-price="1000' in button


def test_f1_history_shows_button_on_legacy_sale_rows(client, db):
    _legacy_buy(db, avg_price=800)
    _legacy_sale(db)

    html = client.get("/orders-and-stock-events").text
    sales_html = html.split('id="sales"', 1)[1]
    button = _correct_button(sales_html, "sales")
    assert button is not None
    assert f'data-date="{d(-10).isoformat()}"' in button
    assert 'data-shares="40"' in button


# ---------------------------------------------------------------- F2


def test_f2_same_day_buy_recorded_after_sale_is_excluded(client, db):
    _seed_stock(db)
    lot1 = _filled_buy(client, shares=100, price=1000, on=-20)
    sale = _sale(client, buy_price=None, executed_shares=50,
                 executed_date=d(-10).isoformat())
    assert float(_sale_row(db, sale["id"])["profit"]) == pytest.approx(10000.0)
    # 同じ -10 日に、売りの後へ記録された買い。
    _filled_buy(client, shares=100, price=2000, on=-10)

    r = _correct_buy(client, lot1["id"], d(-20), 100, 1100)
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale["id"])
    # 記録順に基づく平均は買い1のみ: (1200-1100)×50
    assert float(row["buy_price"]) == pytest.approx(1100.0)
    assert float(row["profit"]) == pytest.approx(5000.0)


def test_f2_same_day_buy_recorded_before_sale_is_included(client, db):
    _seed_stock(db)
    _filled_buy(client, shares=100, price=1000, on=-20)
    _filled_buy(client, shares=100, price=2000, on=-10)
    sale = _sale(client, buy_price=None, executed_shares=50,
                 executed_date=d(-10).isoformat())
    # 登録時点で、同日の買い（記録順が前）まで含む平均 1500。
    row = _sale_row(db, sale["id"])
    assert float(row["buy_price"]) == pytest.approx(1500.0)

    # その売りを訂正しても、記録順が前の同日買いは平均に残る。
    r = _correct_sale(client, sale["id"], d(-10), 50, 1800)
    assert r.status_code == 204, r.text
    row = _sale_row(db, sale["id"])
    assert float(row["buy_price"]) == pytest.approx(1500.0)
    assert float(row["profit"]) == pytest.approx((1800 - 1500) * 50)


# ---------------------------------------------------------------- F3


def test_f3_cancelled_buy_cannot_be_corrected(client, db):
    _seed_stock(db)
    lot = _buy(client, executed_shares=60,
               executed_date=d(-20).isoformat(), status="一部約定")
    r = client.post(f"/api/v1/buys/{lot['id']}/cancel")
    assert r.status_code == 200, r.text

    r = _preview_buy(client, lot["id"], d(-20), 60, 500)
    assert r.status_code == 422, r.text
    r = _correct_buy(client, lot["id"], d(-20), 60, 500)
    assert r.status_code == 422, r.text
    assert float(_buy_row(db, lot["id"])["avg_price"]) == pytest.approx(1000.0)
    assert _holding(db)["shares"] == 60


def test_f3_cancelled_sale_cannot_be_corrected(client, db):
    _seed_stock(db)
    _filled_buy(client, shares=100, price=800, on=-30)
    sale = _sale(client, buy_price=None, executed_shares=40,
                 executed_date=d(-10).isoformat())
    # 一部約定扱いにするため注文株数を上回る形ではなく、取消可能な
    # 状態（未約定分あり）で取消す。
    sale2 = _sale(client, buy_price=None, executed_shares=10,
                  executed_date=d(-9).isoformat())
    r = client.post(f"/api/v1/sales/{sale2['id']}/cancel")
    assert r.status_code == 200, r.text

    r = _preview_sale(client, sale2["id"], d(-9), 10, 1500)
    assert r.status_code == 422, r.text
    r = _correct_sale(client, sale2["id"], d(-9), 10, 1500)
    assert r.status_code == 422, r.text
    assert float(_sale_row(db, sale2["id"])["sell_price"]) == pytest.approx(1200.0)
    # 取消されていない売りは従来どおり訂正できる。
    r = _correct_sale(client, sale["id"], d(-10), 40, 1500)
    assert r.status_code == 204, r.text


# ---------------------------------------------------------------- F4


def test_f4_buy_dialog_defaults_use_primary_event(client, db):
    _seed_stock(db)
    lot = _buy(client, executed_shares=70,
               executed_date=d(-20).isoformat(), status="一部約定")
    r = _add_buy_execution(client, lot["id"],
                           executed_date=d(-5).isoformat(),
                           executed_shares=30, price=1100)
    assert r.status_code == 200, r.text
    # レコードの executed_date は最大日 (-5) に更新されている。
    assert _buy_row(db, lot["id"])["executed_date"] == d(-5)

    html = client.get("/orders-and-stock-events").text
    button = _correct_button(html, "buys")
    assert button is not None
    assert f'data-date="{d(-20).isoformat()}"' in button
    assert 'data-shares="100"' in button
    assert 'data-price="1000' in button


def test_f4_sale_dialog_defaults_use_primary_event(client, db):
    _seed_stock(db)
    _filled_buy(client, shares=100, price=800, on=-30)
    sale = _sale(client, buy_price=None)  # 注文中
    r = _add_sale_execution(client, sale["id"],
                            executed_date=d(-10).isoformat(),
                            executed_shares=30, price=1200)
    assert r.status_code == 200, r.text
    r = _add_sale_execution(client, sale["id"],
                            executed_date=d(-5).isoformat(),
                            executed_shares=20, price=1500)
    assert r.status_code == 200, r.text
    assert _sale_row(db, sale["id"])["executed_date"] == d(-5)

    html = client.get("/orders-and-stock-events").text
    sales_html = html.split('id="sales"', 1)[1]
    button = _correct_button(sales_html, "sales")
    assert button is not None
    # primary は最初の約定 (-10日、1200)、株数は合計 50。
    assert f'data-date="{d(-10).isoformat()}"' in button
    assert 'data-shares="50"' in button
    assert 'data-price="1200' in button


def test_f4_dialog_defaults_follow_correction(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    r = _correct_buy(client, lot["id"], d(-15), 90, 600)
    assert r.status_code == 204, r.text

    html = client.get("/orders-and-stock-events").text
    button = _correct_button(html, "buys")
    assert button is not None
    assert f'data-date="{d(-15).isoformat()}"' in button
    assert 'data-shares="90"' in button
    assert 'data-price="600' in button
