"""Issue #130 分割PR 130b: 訂正と損益再計算（仕様書 §3.3・§3.1）。

連動する取引（口座区分あり）の記録の誤りを、元の記録を書き換えず
訂正イベント（kind='correction'、corrects_event_id で対象を指す）
として積んで直す操作の契約を、実装に先立って失敗するテストで
固定する。対象は API（POST /api/v1/buys/{id}/correction-preview、
POST /api/v1/buys/{id}/corrections、売りも同形の2本）と履歴画面
（/orders-and-stock-events）の表示:

1. 訂正は2段階: プレビュー（状態を変更せず、導出状態の前後値と
   crosses_baseline_on を返す）→ 適用（204）。
   リクエストは {executed_date, executed_shares, price} で、
   executed_date / price は取引の最初の差分イベント（primary
   event）の訂正後の値、executed_shares は取引全体の約定株数
   合計の訂正後の値。primary の delta は「訂正後の合計 − 他の
   差分イベントの実効 delta の合計」に補正される。
2. 訂正イベントは primary の完全な値（event_date / delta_shares /
   price）をすべて持つ。値と日付はまとめて扱い、同じ対象への
   訂正は最新のものが勝つ。元のイベント自体は書き換えない。
3. 適用後、取引レコードを実効値に合わせる: executed_shares は
   実効 delta の合計、executed_date は実効日付の最大、単価
   （買いは avg_price、売りは sell_price）は primary の実効 price。
4. 損益再計算（§3.1 項目13の決定B）: 買いの訂正では同じキーの
   差分イベントを持つすべての売りを、各差分イベントごとに
   「そのイベントを除いた、その日付時点までの導出の平均取得
   単価」で再計算する。売りの訂正ではその売り自身を再計算する。
5. バリデーション（422、存在しない取引は 404）: 訂正後の合計が
   注文株数を超える／訂正後の日付が未来／訂正後の合計が他の
   約定イベントの delta 合計を下回る／口座区分なし取引／差分
   イベントを持たない取引。
6. 導出結果が不整合（株数が負）になる訂正も妨げない。
7. 旧方式（変換前の旧イベント列だけを持つ）取引は、130a の
   変換経路を通してから訂正する。
8. 画面: 口座区分があり差分イベントを持つ行に「訂正」ボタン
   （class=rowbtn）。訂正ダイアログと影響確認の要素を持つ。

Red の確認（想定）: 現行実装に訂正エンドポイントが無いため、
API テストは 404 で失敗し、画面テストはボタンとダイアログが
無いことで失敗する想定。404 を期待するテストと、ボタンを
出さない条件の画面テストは、現行でも合格しうるガード。
"""
import datetime
import re
from decimal import Decimal

import pytest

from app.config import JST

TODAY = datetime.datetime.now(JST).date()
BROKER = "テスト証券"


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


# ------------------------------------------------------------ seed 補助


def _seed_stock(db, code="9999"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト銘柄', '東証') ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.commit()


def _seed_broker(db, name=BROKER):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (name,))
    db.commit()


def _events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id",
        (code,),
    ).fetchall()


def _corrections(db, code="9999"):
    return [e for e in _events(db, code) if e["kind"] == "correction"]


def _primary_event(db, source_type, source_id, code="9999"):
    """取引の最初の差分イベント（訂正対象）。"""
    rows = [
        e for e in _events(db, code)
        if e["source_type"] == source_type
        and e["source_id"] == source_id
        and e["event_date"] is not None
        and e["delta_shares"] is not None
    ]
    assert rows, "差分イベントが無い"
    return rows[0]


def _holding(db, code="9999", account_type="特定", broker=None):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _buy_row(db, lot_id):
    return db.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()


def _sale_row(db, sale_id):
    return db.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()


def _buy_payload(**over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "avg_price": 1000,
        "shares": 100,
        "executed_shares": 0,
        "executed_date": None,
        "status": "注文中",
        "account_type": "特定",
    }
    payload.update(over)
    return payload


def _sale_payload(**over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "buy_price": 800,
        "sell_price": 1200,
        "sell_shares": 100,
        "executed_shares": 0,
        "executed_date": None,
        "status": "自動",
        "account_type": "特定",
    }
    payload.update(over)
    return payload


def _buy(client, **over):
    r = client.post("/api/v1/buys", json=_buy_payload(**over))
    assert r.status_code == 201, r.text
    return r.json()


def _sale(client, **over):
    r = client.post("/api/v1/sales", json=_sale_payload(**over))
    assert r.status_code == 201, r.text
    return r.json()


def _filled_buy(client, shares=100, price=1000, on=-20, **over):
    return _buy(
        client, avg_price=price, shares=shares, executed_shares=shares,
        executed_date=d(on).isoformat(), status="約定済", **over)


def _add_buy_execution(client, lot_id, **over):
    payload = {
        "executed_date": d(-5).isoformat(),
        "executed_shares": 30,
        "price": 1100,
    }
    payload.update(over)
    return client.post(f"/api/v1/buys/{lot_id}/executions", json=payload)


def _add_sale_execution(client, sale_id, **over):
    payload = {
        "executed_date": d(-5).isoformat(),
        "executed_shares": 30,
        "price": 1200,
    }
    payload.update(over)
    return client.post(
        f"/api/v1/sales/{sale_id}/executions", json=payload)


def _corr(on, shares, price):
    """訂正リクエストボディ（3項目とも常に送る）。"""
    return {
        "executed_date": on.isoformat(),
        "executed_shares": shares,
        "price": price,
    }


def _correct_buy(client, lot_id, on, shares, price):
    return client.post(
        f"/api/v1/buys/{lot_id}/corrections", json=_corr(on, shares, price))


def _correct_sale(client, sale_id, on, shares, price):
    return client.post(
        f"/api/v1/sales/{sale_id}/corrections",
        json=_corr(on, shares, price))


def _preview_buy(client, lot_id, on, shares, price):
    return client.post(
        f"/api/v1/buys/{lot_id}/correction-preview",
        json=_corr(on, shares, price))


def _preview_sale(client, sale_id, on, shares, price):
    return client.post(
        f"/api/v1/sales/{sale_id}/correction-preview",
        json=_corr(on, shares, price))


def _seed_baseline(db, code="9999", account_type="特定", broker=None,
                   on=None, shares=100, avg_price=1000):
    """基点イベントを直接置く（test_trade_baseline_choice_129d と同じ形）。"""
    row = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, abs_shares, abs_avg_price, event_date)"
        " VALUES (%s,%s,%s,'baseline','manual',NULL,%s,%s,%s)"
        " RETURNING id",
        (code, account_type, broker, shares, avg_price, on),
    ).fetchone()
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s,%s,%s,%s,%s)"
        " ON CONFLICT DO NOTHING",
        (code, account_type, broker, avg_price, shares),
    )
    db.commit()
    return row["id"]


# ------------------------------------------------------- 買いの訂正: 適用


def test_buy_correction_shares_updates_holding_record_and_event(
        client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    primary = _primary_event(db, "buy_lot", lot["id"])

    r = _correct_buy(client, lot["id"], d(-20), 60, 1000)
    assert r.status_code == 204, r.text

    holding = _holding(db)
    assert holding["shares"] == 60
    assert float(holding["avg_price"]) == pytest.approx(1000.0)
    row = _buy_row(db, lot["id"])
    assert row["executed_shares"] == 60
    assert row["executed_date"] == d(-20)
    assert float(row["avg_price"]) == pytest.approx(1000.0)

    # 訂正イベントは primary の完全な値を持ち、元は書き換えない。
    corrections = _corrections(db)
    assert len(corrections) == 1
    corr = corrections[0]
    assert corr["corrects_event_id"] == primary["id"]
    assert corr["event_date"] == d(-20)
    assert corr["delta_shares"] == 60
    assert float(corr["price"]) == pytest.approx(1000.0)
    primary_now = _primary_event(db, "buy_lot", lot["id"])
    assert primary_now["delta_shares"] == 100


def test_buy_correction_price_updates_average_and_record(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)

    r = _correct_buy(client, lot["id"], d(-20), 100, 500)
    assert r.status_code == 204, r.text

    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == pytest.approx(500.0)
    row = _buy_row(db, lot["id"])
    assert float(row["avg_price"]) == pytest.approx(500.0)
    assert row["executed_shares"] == 100


def test_buy_correction_date_moves_event_without_rewriting_original(
        client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    primary = _primary_event(db, "buy_lot", lot["id"])

    r = _correct_buy(client, lot["id"], d(-8), 100, 1000)
    assert r.status_code == 204, r.text

    row = _buy_row(db, lot["id"])
    assert row["executed_date"] == d(-8)
    corrections = _corrections(db)
    assert len(corrections) == 1
    assert corrections[0]["corrects_event_id"] == primary["id"]
    assert corrections[0]["event_date"] == d(-8)
    # 元のイベントの日付は書き換わらない（訂正は積むもの）。
    primary_now = _primary_event(db, "buy_lot", lot["id"])
    assert primary_now["event_date"] == d(-20)
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == pytest.approx(1000.0)


def test_buy_correction_with_executions_corrects_primary_delta(
        client, db):
    _seed_stock(db)
    lot = _buy(client, executed_shares=60,
               executed_date=d(-20).isoformat(), status="一部約定")
    r = _add_buy_execution(
        client, lot["id"], executed_date=d(-10).isoformat(),
        executed_shares=40, price=2000)
    assert r.status_code == 200, r.text
    primary = _primary_event(db, "buy_lot", lot["id"])
    assert primary["delta_shares"] == 60

    # 合計 100 → 80 に訂正: primary は 80 − 40（他の約定）= 40 に補正。
    r = _correct_buy(client, lot["id"], d(-20), 80, 500)
    assert r.status_code == 204, r.text

    corrections = _corrections(db)
    assert len(corrections) == 1
    corr = corrections[0]
    assert corr["corrects_event_id"] == primary["id"]
    assert corr["delta_shares"] == 40
    assert float(corr["price"]) == pytest.approx(500.0)
    assert corr["event_date"] == d(-20)

    holding = _holding(db)
    assert holding["shares"] == 80
    # (40×500 + 40×2000) / 80
    assert float(holding["avg_price"]) == pytest.approx(1250.0)
    row = _buy_row(db, lot["id"])
    assert row["executed_shares"] == 80
    # 実効日付の最大は、動かしていない約定追加の日付のまま。
    assert row["executed_date"] == d(-10)
    assert float(row["avg_price"]) == pytest.approx(500.0)


def test_buy_correction_second_correction_wins(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)

    r = _correct_buy(client, lot["id"], d(-18), 100, 800)
    assert r.status_code == 204, r.text
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == pytest.approx(800.0)
    assert _buy_row(db, lot["id"])["executed_date"] == d(-18)

    # 値と日付をまとめて、最新の訂正が勝つ。
    r = _correct_buy(client, lot["id"], d(-15), 90, 600)
    assert r.status_code == 204, r.text
    assert len(_corrections(db)) == 2
    holding = _holding(db)
    assert holding["shares"] == 90
    assert float(holding["avg_price"]) == pytest.approx(600.0)
    row = _buy_row(db, lot["id"])
    assert row["executed_shares"] == 90
    assert row["executed_date"] == d(-15)
    assert float(row["avg_price"]) == pytest.approx(600.0)


def test_buy_correction_allows_inconsistent_derivation(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    sale = _sale(client, buy_price=None, executed_shares=100,
                 executed_date=d(-10).isoformat())
    assert _holding(db) is None  # 全株売却済み

    # 買いを 40 株に訂正すると導出は −60 株になるが、訂正は妨げない。
    r = _correct_buy(client, lot["id"], d(-20), 40, 1000)
    assert r.status_code == 204, r.text
    holding = _holding(db)
    assert holding is not None
    assert holding["shares"] == -60
    assert _buy_row(db, lot["id"])["executed_shares"] == 40
    assert _sale_row(db, sale["id"])["executed_shares"] == 100


# ------------------------------------------------------- 売りの訂正: 適用


def _buy_and_sale(client, *, buy_price=800, sell_shares=40,
                  sell_price=1200, buy_on=-30, sale_on=-10):
    """買い 100 株 → 売り（登録時に損益が平均取得単価で確定する）。"""
    _filled_buy(client, shares=100, price=buy_price, on=buy_on)
    return _sale(
        client, buy_price=None, sell_price=sell_price,
        executed_shares=sell_shares,
        executed_date=d(sale_on).isoformat())


def test_sale_correction_price_recalculates_own_profit(client, db):
    _seed_stock(db)
    sale = _buy_and_sale(client)
    row = _sale_row(db, sale["id"])
    assert float(row["profit"]) == pytest.approx((1200 - 800) * 40)
    assert float(row["buy_price"]) == pytest.approx(800.0)

    r = _correct_sale(client, sale["id"], d(-10), 40, 1500)
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale["id"])
    assert float(row["sell_price"]) == pytest.approx(1500.0)
    assert float(row["profit"]) == pytest.approx((1500 - 800) * 40)
    assert float(row["buy_price"]) == pytest.approx(800.0)
    holding = _holding(db)
    assert holding["shares"] == 60
    assert float(holding["avg_price"]) == pytest.approx(800.0)


def test_sale_correction_shares_recalculates_profit_and_holding(
        client, db):
    _seed_stock(db)
    sale = _buy_and_sale(client)

    r = _correct_sale(client, sale["id"], d(-10), 25, 1200)
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale["id"])
    assert row["executed_shares"] == 25
    assert float(row["profit"]) == pytest.approx((1200 - 800) * 25)
    holding = _holding(db)
    assert holding["shares"] == 75
    assert float(holding["avg_price"]) == pytest.approx(800.0)


def test_sale_correction_date_recalculates_profit_at_new_date(
        client, db):
    _seed_stock(db)
    _filled_buy(client, shares=100, price=800, on=-30)
    _filled_buy(client, shares=100, price=2000, on=-15)
    sale = _sale(client, buy_price=None, sell_price=1200,
                 executed_shares=50,
                 executed_date=d(-20).isoformat())
    row = _sale_row(db, sale["id"])
    # 登録時点（d-20）までの平均は 800。
    assert float(row["buy_price"]) == pytest.approx(800.0)
    assert float(row["profit"]) == pytest.approx((1200 - 800) * 50)

    # 売りを d-10 に移すと、2件目の買いも平均に入る。
    r = _correct_sale(client, sale["id"], d(-10), 50, 1200)
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale["id"])
    assert row["executed_date"] == d(-10)
    assert float(row["buy_price"]) == pytest.approx(1400.0)
    assert float(row["profit"]) == pytest.approx((1200 - 1400) * 50)
    holding = _holding(db)
    assert holding["shares"] == 150
    assert float(holding["avg_price"]) == pytest.approx(1400.0)


def test_sale_correction_with_executions_recalculates_each_event(
        client, db):
    _seed_stock(db)
    _filled_buy(client, shares=100, price=800, on=-30)
    sale = _sale(client, buy_price=None)  # 注文中（差分イベントなし）
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(-10).isoformat(),
        executed_shares=30, price=1200)
    assert r.status_code == 200, r.text
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(-5).isoformat(),
        executed_shares=20, price=1500)
    assert r.status_code == 200, r.text
    row = _sale_row(db, sale["id"])
    assert float(row["profit"]) == pytest.approx(
        (1200 - 800) * 30 + (1500 - 800) * 20)
    primary = _primary_event(db, "sale", sale["id"])
    assert primary["delta_shares"] == -30

    # 合計 50 → 40、primary の単価 1200 → 1000 に訂正。
    # primary の delta は 40 − 20 = 20 に補正される。
    r = _correct_sale(client, sale["id"], d(-10), 40, 1000)
    assert r.status_code == 204, r.text

    corrections = _corrections(db)
    assert len(corrections) == 1
    assert corrections[0]["corrects_event_id"] == primary["id"]
    assert corrections[0]["delta_shares"] == -20
    row = _sale_row(db, sale["id"])
    assert row["executed_shares"] == 40
    assert float(row["sell_price"]) == pytest.approx(1000.0)
    assert row["executed_date"] == d(-5)
    # 損益は約定ごと: (1000−800)×20 + (1500−800)×20
    assert float(row["profit"]) == pytest.approx(
        (1000 - 800) * 20 + (1500 - 800) * 20)
    assert float(row["buy_price"]) == pytest.approx(800.0)
    holding = _holding(db)
    assert holding["shares"] == 60
    assert float(holding["avg_price"]) == pytest.approx(800.0)


# ------------------------------------------- 買いの訂正 → 売りの損益再計算


def test_buy_correction_recalculates_later_sale_profit(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    sale = _sale(client, buy_price=None, executed_shares=40,
                 executed_date=d(-10).isoformat())
    row = _sale_row(db, sale["id"])
    assert float(row["profit"]) == pytest.approx((1200 - 1000) * 40)
    assert float(row["buy_price"]) == pytest.approx(1000.0)

    r = _correct_buy(client, lot["id"], d(-20), 100, 500)
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale["id"])
    assert float(row["profit"]) == pytest.approx((1200 - 500) * 40)
    assert float(row["buy_price"]) == pytest.approx(500.0)
    holding = _holding(db)
    assert holding["shares"] == 60
    assert float(holding["avg_price"]) == pytest.approx(500.0)


def test_buy_correction_leaves_earlier_sale_profit_unchanged(client, db):
    _seed_stock(db)
    _filled_buy(client, shares=100, price=800, on=-30)
    sale = _sale(client, buy_price=None, executed_shares=50,
                 executed_date=d(-25).isoformat())
    lot2 = _filled_buy(client, shares=100, price=2000, on=-20)
    row = _sale_row(db, sale["id"])
    assert float(row["profit"]) == pytest.approx((1200 - 800) * 50)

    # 売りより後の買いを訂正しても、その売りの損益は変わらない。
    r = _correct_buy(client, lot2["id"], d(-20), 100, 500)
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale["id"])
    assert float(row["profit"]) == pytest.approx((1200 - 800) * 50)
    assert float(row["buy_price"]) == pytest.approx(800.0)
    holding = _holding(db)
    assert holding["shares"] == 150
    # (50×800 + 100×500) / 150
    assert float(holding["avg_price"]) == pytest.approx(600.0)


def test_buy_correction_shares_recalculates_sale_profit(client, db):
    _seed_stock(db)
    lot1 = _buy(client, avg_price=1000, shares=300, executed_shares=100,
                executed_date=d(-30).isoformat(), status="一部約定")
    _filled_buy(client, shares=100, price=2000, on=-20)
    sale = _sale(client, buy_price=None, sell_price=1500,
                 executed_shares=50,
                 executed_date=d(-10).isoformat())
    row = _sale_row(db, sale["id"])
    assert float(row["buy_price"]) == pytest.approx(1500.0)
    assert float(row["profit"]) == pytest.approx(0.0)

    # 1件目の買いを 100 → 300 株に訂正すると売り時点の平均が下がる。
    r = _correct_buy(client, lot1["id"], d(-30), 300, 1000)
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale["id"])
    # (300×1000 + 100×2000) / 400 = 1250
    assert float(row["buy_price"]) == pytest.approx(1250.0)
    assert float(row["profit"]) == pytest.approx((1500 - 1250) * 50)
    holding = _holding(db)
    assert holding["shares"] == 350
    assert float(holding["avg_price"]) == pytest.approx(1250.0)


def test_buy_correction_recalculates_sale_with_multiple_executions(
        client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=200, price=1000, on=-30)
    sale = _sale(client, buy_price=None)  # 注文中
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(-10).isoformat(),
        executed_shares=30, price=1200)
    assert r.status_code == 200, r.text
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(-5).isoformat(),
        executed_shares=20, price=1500)
    assert r.status_code == 200, r.text
    row = _sale_row(db, sale["id"])
    assert float(row["profit"]) == pytest.approx(
        (1200 - 1000) * 30 + (1500 - 1000) * 20)

    r = _correct_buy(client, lot["id"], d(-30), 200, 600)
    assert r.status_code == 204, r.text

    # 約定ごとに、その約定を除いた時点の平均（600）で再計算する。
    row = _sale_row(db, sale["id"])
    assert float(row["profit"]) == pytest.approx(
        (1200 - 600) * 30 + (1500 - 600) * 20)
    assert float(row["buy_price"]) == pytest.approx(600.0)
    holding = _holding(db)
    assert holding["shares"] == 150
    assert float(holding["avg_price"]) == pytest.approx(600.0)


# ------------------------------------------------------------ プレビュー


def test_buy_correction_preview_returns_before_after_without_changes(
        client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)

    r = _preview_buy(client, lot["id"], d(-20), 60, 500)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 100
    assert body["shares_after"] == 60
    assert body["avg_before"] == pytest.approx(1000.0)
    assert body["avg_after"] == pytest.approx(500.0)
    assert body["crosses_baseline_on"] is None

    # プレビューは状態を変更しない。
    assert _corrections(db) == []
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == pytest.approx(1000.0)
    row = _buy_row(db, lot["id"])
    assert row["executed_shares"] == 100
    assert float(row["avg_price"]) == pytest.approx(1000.0)


def test_sale_correction_preview_returns_before_after_without_changes(
        client, db):
    _seed_stock(db)
    sale = _buy_and_sale(client)

    r = _preview_sale(client, sale["id"], d(-10), 25, 1500)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 60
    assert body["shares_after"] == 75
    assert body["avg_before"] == pytest.approx(800.0)
    assert body["avg_after"] == pytest.approx(800.0)
    assert body["crosses_baseline_on"] is None

    assert _corrections(db) == []
    row = _sale_row(db, sale["id"])
    assert row["executed_shares"] == 40
    assert float(row["profit"]) == pytest.approx((1200 - 800) * 40)
    assert _holding(db)["shares"] == 60


def test_preview_crosses_baseline_when_date_moves_across(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=1000)

    r = _preview_buy(client, lot["id"], d(-5), 100, 1000)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["crosses_baseline_on"] == d(-10).isoformat()
    # 基点に吸収されていた買いが、基点の後ろに移ると効く。
    assert body["shares_before"] == 100
    assert body["shares_after"] == 200
    assert body["avg_after"] == pytest.approx(1000.0)
    assert _corrections(db) == []


def test_preview_crosses_baseline_picks_earliest_in_interval(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    _seed_baseline(db, on=d(-15), shares=100, avg_price=1000)
    _seed_baseline(db, on=d(-12), shares=100, avg_price=1000)

    r = _preview_buy(client, lot["id"], d(-5), 100, 1000)
    assert r.status_code == 200, r.text
    assert r.json()["crosses_baseline_on"] == d(-15).isoformat()


def test_preview_no_cross_when_baseline_outside_interval(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    _seed_baseline(db, on=d(-3), shares=100, avg_price=1000)

    r = _preview_buy(client, lot["id"], d(-5), 100, 1000)
    assert r.status_code == 200, r.text
    assert r.json()["crosses_baseline_on"] is None


def test_preview_interval_excludes_departure_includes_arrival(
        client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)
    _seed_baseline(db, on=d(-20), shares=100, avg_price=1000)
    _seed_baseline(db, on=d(-5), shares=100, avg_price=1000)

    # 区間は出発日（d-20）を含まず、到着日（d-5）を含む。
    r = _preview_buy(client, lot["id"], d(-5), 100, 1000)
    assert r.status_code == 200, r.text
    assert r.json()["crosses_baseline_on"] == d(-5).isoformat()


# ------------------------------------------------------- バリデーション


def test_buy_correction_total_over_order_is_422(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)

    r = _correct_buy(client, lot["id"], d(-20), 101, 1000)
    assert r.status_code == 422, r.text
    assert _corrections(db) == []
    assert _buy_row(db, lot["id"])["executed_shares"] == 100
    assert _holding(db)["shares"] == 100


def test_sale_correction_total_over_order_is_422(client, db):
    _seed_stock(db)
    _filled_buy(client, shares=200, price=800, on=-30)
    sale = _sale(client, buy_price=None, executed_shares=40,
                 executed_date=d(-10).isoformat())

    r = _correct_sale(client, sale["id"], d(-10), 101, 1200)
    assert r.status_code == 422, r.text
    assert _corrections(db) == []
    assert _sale_row(db, sale["id"])["executed_shares"] == 40


def test_buy_correction_future_date_is_422(client, db):
    _seed_stock(db)
    lot = _filled_buy(client, shares=100, price=1000, on=-20)

    r = _correct_buy(client, lot["id"], d(1), 100, 1000)
    assert r.status_code == 422, r.text
    assert _corrections(db) == []
    assert _buy_row(db, lot["id"])["executed_date"] == d(-20)


def test_buy_correction_total_below_other_executions_is_422(client, db):
    _seed_stock(db)
    lot = _buy(client, executed_shares=60,
               executed_date=d(-20).isoformat(), status="一部約定")
    r = _add_buy_execution(
        client, lot["id"], executed_date=d(-10).isoformat(),
        executed_shares=40, price=2000)
    assert r.status_code == 200, r.text

    # 他の約定（40株）を下回る合計では primary の delta が負になる。
    r = _correct_buy(client, lot["id"], d(-20), 30, 1000)
    assert r.status_code == 422, r.text
    assert _corrections(db) == []
    assert _buy_row(db, lot["id"])["executed_shares"] == 100


def test_buy_correction_without_account_type_is_422(client, db):
    _seed_stock(db)
    payload = _buy_payload(executed_shares=100,
                           executed_date=d(-20).isoformat(),
                           status="約定済")
    del payload["account_type"]
    r = client.post("/api/v1/buys", json=payload)
    assert r.status_code == 201, r.text
    lot = r.json()

    r = _correct_buy(client, lot["id"], d(-20), 60, 1000)
    assert r.status_code == 422, r.text
    assert _buy_row(db, lot["id"])["executed_shares"] == 100


def test_sale_correction_without_account_type_is_422(client, db):
    _seed_stock(db)
    payload = _sale_payload(executed_shares=40,
                            executed_date=d(-10).isoformat())
    del payload["account_type"]
    r = client.post("/api/v1/sales", json=payload)
    assert r.status_code == 201, r.text
    sale = r.json()

    r = _correct_sale(client, sale["id"], d(-10), 25, 1200)
    assert r.status_code == 422, r.text
    assert _sale_row(db, sale["id"])["executed_shares"] == 40


def test_buy_correction_without_executions_is_422(client, db):
    _seed_stock(db)
    lot = _buy(client)  # 注文中: 差分イベントを持たない

    r = _correct_buy(client, lot["id"], d(-5), 10, 1000)
    assert r.status_code == 422, r.text
    assert _corrections(db) == []


def test_buy_correction_not_found_is_404(client, db):
    _seed_stock(db)
    r = _correct_buy(client, 999999, d(-5), 10, 1000)
    assert r.status_code == 404, r.text
    r = _preview_buy(client, 999999, d(-5), 10, 1000)
    assert r.status_code == 404, r.text


def test_sale_correction_not_found_is_404(client, db):
    _seed_stock(db)
    r = _correct_sale(client, 999999, d(-5), 10, 1000)
    assert r.status_code == 404, r.text
    r = _preview_sale(client, 999999, d(-5), 10, 1000)
    assert r.status_code == 404, r.text


# ------------------------------------------------------- 旧方式の取引


def _set_holding(db, shares, avg_price, code="9999",
                 account_type="特定", broker=None):
    if shares == 0:
        db.execute(
            "DELETE FROM holdings WHERE code = %s"
            " AND account_type = %s AND broker IS NOT DISTINCT FROM %s",
            (code, account_type, broker),
        )
        return
    cur = db.execute(
        "UPDATE holdings SET shares = %s, avg_price = %s"
        " WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (shares, avg_price, code, account_type, broker),
    )
    if cur.rowcount == 0:
        db.execute(
            "INSERT INTO holdings(code, account_type, broker,"
            " avg_price, shares) VALUES (%s, %s, %s, %s, %s)",
            (code, account_type, broker, avg_price, shares),
        )


def _state(db, code="9999", account_type="特定", broker=None):
    holding = _holding(db, code, account_type, broker)
    if holding is None:
        return (0, None)
    return (holding["shares"], holding["avg_price"])


def _record_legacy_event(db, *, kind, source_type, source_id, delta,
                         before, after, broker=None, code="9999",
                         account_type="特定"):
    """event_date を持たない（旧モデル）イベントを1件積む。"""
    row = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, shares_before,"
        " shares_after, avg_price_before, avg_price_after)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (code, account_type, broker, kind, source_type, source_id,
         delta, before[0], after[0], before[1], after[1]),
    ).fetchone()
    return row["id"]


def _legacy_buy(db, *, executed=100, avg_price=1000, on=-20,
                order_shares=100, broker=None, code="9999"):
    """旧モデルイベントだけを持つ買いを直接積む（130a と同じ流儀）。"""
    _seed_stock(db, code)
    before = _state(db, code, "特定", broker)
    total = Decimal(before[0]) * before[1] if before[1] is not None \
        else Decimal(0)
    new_shares = before[0] + executed
    after = (new_shares,
             (total + Decimal(executed) * Decimal(avg_price))
             / Decimal(new_shares))
    lot = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, broker, executed_shares, executed_date)"
        " VALUES (%s, 'テスト銘柄', %s, %s, '約定済', '特定', %s, %s, %s)"
        " RETURNING *",
        (code, avg_price, order_shares, broker, executed, d(on)),
    ).fetchone()
    _set_holding(db, after[0], after[1], code, "特定", broker)
    event_id = _record_legacy_event(
        db, kind="buy", source_type="buy_lot", source_id=lot["id"],
        delta=executed, before=before, after=after, broker=broker,
        code=code)
    db.commit()
    return lot["id"], event_id


def _legacy_sale(db, *, executed=40, buy_price=800, sell_price=1200,
                 on=-10, sell_shares=100, broker=None, code="9999"):
    """旧モデルイベントだけを持つ売りを直接積む（130a と同じ流儀）。"""
    _seed_stock(db, code)
    before = _state(db, code, "特定", broker)
    remaining = before[0] - executed
    after = (remaining, before[1]) if remaining else (0, None)
    sale = db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price,"
        " sell_shares, executed_shares, profit, status, account_type,"
        " broker, executed_date)"
        " VALUES (%s, 'テスト銘柄', %s, %s, %s, %s, %s, '約定済',"
        " '特定', %s, %s) RETURNING *",
        (code, buy_price, sell_price, sell_shares, executed,
         (sell_price - buy_price) * executed, broker, d(on)),
    ).fetchone()
    _set_holding(db, after[0], after[1], code, "特定", broker)
    event_id = _record_legacy_event(
        db, kind="sell", source_type="sale", source_id=sale["id"],
        delta=-executed, before=before, after=after, broker=broker,
        code=code)
    db.commit()
    return sale["id"], event_id


def test_legacy_buy_correction_applies_after_conversion(client, db):
    lot_id, legacy_event_id = _legacy_buy(db)

    r = _correct_buy(client, lot_id, d(-20), 100, 500)
    assert r.status_code == 204, r.text

    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == pytest.approx(500.0)
    row = _buy_row(db, lot_id)
    assert float(row["avg_price"]) == pytest.approx(500.0)

    # 変換で旧イベントが新モデル化され、訂正がそのイベントに付く。
    converted = [e for e in _events(db) if e["id"] == legacy_event_id]
    assert converted[0]["event_date"] == d(-20)
    corrections = _corrections(db)
    assert len(corrections) == 1
    assert corrections[0]["corrects_event_id"] == legacy_event_id
    assert float(corrections[0]["price"]) == pytest.approx(500.0)


def test_legacy_sale_correction_applies_after_conversion(client, db):
    _legacy_buy(db, avg_price=800)
    sale_id, legacy_event_id = _legacy_sale(db)
    row = _sale_row(db, sale_id)
    assert float(row["profit"]) == pytest.approx((1200 - 800) * 40)

    r = _correct_sale(client, sale_id, d(-10), 40, 1500)
    assert r.status_code == 204, r.text

    row = _sale_row(db, sale_id)
    assert float(row["sell_price"]) == pytest.approx(1500.0)
    assert float(row["profit"]) == pytest.approx((1500 - 800) * 40)
    assert float(row["buy_price"]) == pytest.approx(800.0)
    holding = _holding(db)
    assert holding["shares"] == 60
    assert float(holding["avg_price"]) == pytest.approx(800.0)
    corrections = _corrections(db)
    assert len(corrections) == 1
    assert corrections[0]["corrects_event_id"] == legacy_event_id


# ------------------------------------------------------------ OpenAPI


def test_openapi_documents_correction_endpoints(client, db):
    doc = client.get("/openapi.json").json()
    assert "/api/v1/buys/{lot_id}/correction-preview" in doc["paths"]
    assert "/api/v1/buys/{lot_id}/corrections" in doc["paths"]
    assert "/api/v1/sales/{sale_id}/correction-preview" in doc["paths"]
    assert "/api/v1/sales/{sale_id}/corrections" in doc["paths"]


# ------------------------------------------------------------ 画面


def _rows(html):
    return re.findall(r"<tr>.*?</tr>", html, re.S)


def _row_for(html, code):
    for row in _rows(html):
        if f">{code}<" in row or f'">{code}<' in row or code in row:
            return row
    raise AssertionError(f"row for {code} not found")


_CORRECTION_BUTTON = r'<button[^>]*class="rowbtn"[^>]*>訂正</button>'


def test_history_shows_correction_button_on_linked_rows(client, db):
    _seed_stock(db, "9101")
    _seed_stock(db, "9102")
    _filled_buy(client, code="9101")
    _filled_buy(client, code="9102", price=800)
    _sale(client, code="9102", buy_price=None, executed_shares=40,
          executed_date=d(-10).isoformat())

    html = client.get("/orders-and-stock-events").text
    buy_row = _row_for(html, "9101")
    assert re.search(_CORRECTION_BUTTON, buy_row)
    sales_html = html.split('id="sales"', 1)[1]
    sale_row = _row_for(sales_html, "9102")
    assert re.search(_CORRECTION_BUTTON, sale_row)


def test_history_hides_correction_button_on_unlinked_rows(client, db):
    _seed_stock(db, "9201")
    _seed_stock(db, "9202")
    buy_payload = _buy_payload(
        code="9201", executed_shares=100,
        executed_date=d(-20).isoformat(), status="約定済")
    del buy_payload["account_type"]
    r = client.post("/api/v1/buys", json=buy_payload)
    assert r.status_code == 201, r.text
    sale_payload = _sale_payload(
        code="9202", executed_shares=40,
        executed_date=d(-10).isoformat())
    del sale_payload["account_type"]
    r = client.post("/api/v1/sales", json=sale_payload)
    assert r.status_code == 201, r.text

    html = client.get("/orders-and-stock-events").text
    # 是正・第2弾で仕様変更: 訂正ボタンは隠さず disabled で出す。
    assert re.search(
        r'<button[^>]*data-correct="buys"[^>]*disabled[^>]*>訂正</button>',
        _row_for(html, "9201"))
    sales_html = html.split('id="sales"', 1)[1]
    assert re.search(
        r'<button[^>]*data-correct="sales"[^>]*disabled[^>]*>訂正</button>',
        _row_for(sales_html, "9202"))


def test_history_hides_correction_button_without_executions(client, db):
    _seed_stock(db, "9301")
    _buy(client, code="9301")  # 口座区分あり・注文中（差分イベントなし）

    html = client.get("/orders-and-stock-events").text
    # 是正・第2弾で仕様変更: 訂正ボタンは隠さず disabled で出す。
    assert re.search(
        r'<button[^>]*data-correct="buys"[^>]*disabled[^>]*>訂正</button>',
        _row_for(html, "9301"))


def test_history_has_correction_dialog_and_preview(client, db):
    _seed_stock(db)
    _filled_buy(client)

    html = client.get("/orders-and-stock-events").text
    # 訂正ダイアログ: 約定日・約定株数・単価の入力欄を持つ。
    dialog = None
    for chunk in re.findall(
            r'<div class="dlg-overlay".*?</form>\s*</div>\s*</div>',
            html, re.S):
        if "訂正" in chunk and 'name="price"' in chunk:
            dialog = chunk
            break
    assert dialog is not None
    assert 'name="executed_date"' in dialog
    assert 'name="executed_shares"' in dialog
    assert 'name="price"' in dialog
    # 影響確認はプレビュー API で行い、適用は corrections へ送る。
    assert "/correction-preview" in html
    assert "/corrections" in html
    # プレビュー表示に「一覧に反映済み」の文言は使わない。
    assert "一覧に反映済み" not in html
