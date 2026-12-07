"""Issue #129 分割PR 129b: 約定の追加（仕様書 §3.1）。

注文レコードへの「約定を追加する」操作の契約を、実装に先立って
失敗するテストで固定する。対象は API（web/app/main.py の
POST /api/v1/buys/{lot_id}/executions と
POST /api/v1/sales/{sale_id}/executions。振る舞いはサービス層が
担い、API はその結果を返す）と履歴画面（/orders-and-stock-events）の表示:

1. 約定追加は約定日・約定株数・約定単価を受け取り（JSON の
   executed_date / executed_shares / price）、更新後の取引レコードを
   返す（200）。進捗は元の取引と同じ source（source_type /
   source_id）を持つ差分イベントとして holding_events に積む
   （kind は buy / sell、event_date は約定日、delta_shares は
   符号付き、price は約定単価）。保有は導出で反映される。
2. 約定株数の合計が注文株数を超える追加はエラー（買い・売り共通、
   API は 422、イベントも積まない）。約定日が未来日（JST の今日
   より後）の追加もエラー（422）。
3. 取り消した注文への約定追加はできない（API は 409）。
   完全約定した注文への追加は、合計超過として 422 になる。
4. 売りの約定追加では、その約定の発生時点（約定日）までの導出で
   カバー判定を行い、保有が不足する場合は 422 で追加しない。
   損益は約定ごとに、その時点の平均取得単価で
   （約定単価 − 平均取得単価）× 約定株数を計算し、sales.profit に
   累計する。
5. 取引レコードの executed_shares は約定合計に更新され、
   executed_date は最新の約定日になる。状態（注文中／一部約定／
   約定済）は導出のまま正しく変わる。
6. 口座区分なしの注文への約定追加は、イベントを生まないが、
   約定合計の記録と検証（合計超過・未来日・取消済み）は同じく行う。
7. executed_shares が NULL の行（旧データ）は約定追加できない
   （API はエラーを返す）。
8. 画面: 売買履歴の表の行に「約定を追加」ボタン（取消済み・
   約定済みの行には出さない）を置き、ダイアログで約定日・
   約定株数・約定単価を入力して送信する。

サービス層の新しい関数の名前・引数は分割仕様で指定されていない
ため、契約は API の形で固定する（API の振る舞いはサービス層の
振る舞いそのものである）。

Red の確認（想定）: 現行実装に約定追加のエンドポイントが無いため、
API テストは 404／405 で失敗し、画面テストはボタンとダイアログが
無いことで失敗する想定。
"""
import datetime
import re

import pytest

from app.config import JST

TODAY = datetime.datetime.now(JST).date()
BROKER = "テスト証券"


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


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
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id", (code,)
    ).fetchall()


def _holding(db, code="9999", account_type="特定", broker=None):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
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
    return client.post(f"/api/v1/sales/{sale_id}/executions", json=payload)


def _buy_row(db, lot_id):
    return db.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()


def _sale_row(db, sale_id):
    return db.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()


# ------------------------------------------------------- 買い: 基本の進捗


def test_api_buy_execution_posts_same_source_delta_and_rebuilds(client, db):
    _seed_stock(db)
    lot = _buy(client)
    r = _add_buy_execution(client, lot["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    # 更新後の取引レコード: 約定合計と最新の約定日、導出された状態。
    assert body["executed_shares"] == 30
    assert body["executed_date"] == d(-5).isoformat()
    assert body["status"] == "一部約定"
    row = _buy_row(db, lot["id"])
    assert row["executed_shares"] == 30
    assert row["executed_date"] == d(-5)

    events = _events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "buy"
    assert ev["event_date"] == d(-5)
    assert ev["delta_shares"] == 30
    assert float(ev["price"]) == 1100.0
    assert ev["source_type"] == "buy_lot"
    assert ev["source_id"] == lot["id"]
    assert ev["account_type"] == "特定"

    holding = _holding(db)
    assert holding is not None
    assert holding["shares"] == 30
    # 保有の平均取得単価は注文単価ではなく約定単価で付く。
    assert float(holding["avg_price"]) == 1100.0


def test_api_buy_executions_accumulate_weighted_average_and_latest_date(
        client, db):
    _seed_stock(db)
    lot = _buy(client)
    r1 = _add_buy_execution(
        client, lot["id"], executed_date=d(-10).isoformat(),
        executed_shares=30, price=1000)
    assert r1.status_code == 200, r1.text
    r2 = _add_buy_execution(
        client, lot["id"], executed_date=d(-5).isoformat(),
        executed_shares=20, price=2000)
    assert r2.status_code == 200, r2.text
    assert r2.json()["executed_shares"] == 50
    assert r2.json()["executed_date"] == d(-5).isoformat()
    assert r2.json()["status"] == "一部約定"

    events = _events(db)
    assert [ev["delta_shares"] for ev in events] == [30, 20]
    assert [ev["event_date"] for ev in events] == [d(-10), d(-5)]
    assert [float(ev["price"]) for ev in events] == [1000.0, 2000.0]
    assert all(ev["source_type"] == "buy_lot" for ev in events)
    assert all(ev["source_id"] == lot["id"] for ev in events)

    holding = _holding(db)
    assert holding["shares"] == 50
    # (1000*30 + 2000*20) / 50
    assert float(holding["avg_price"]) == pytest.approx(1400.0)


def test_api_buy_execution_completing_order_marks_filled(client, db):
    _seed_stock(db)
    lot = _buy(client, executed_shares=40,
               executed_date=d(-10).isoformat())
    r = _add_buy_execution(
        client, lot["id"], executed_shares=60, price=1000)
    assert r.status_code == 200, r.text
    assert r.json()["executed_shares"] == 100
    assert r.json()["status"] == "約定済"
    holding = _holding(db)
    assert holding["shares"] == 100
    listed = {row["id"]: row for row in client.get("/api/v1/buys").json()}
    assert listed[lot["id"]]["status"] == "約定済"
    assert listed[lot["id"]]["executed_shares"] == 100


def test_api_buy_execution_keeps_broker_key(client, db):
    _seed_stock(db)
    _seed_broker(db)
    lot = _buy(client, broker=BROKER)
    r = _add_buy_execution(client, lot["id"])
    assert r.status_code == 200, r.text
    events = _events(db)
    assert len(events) == 1
    assert events[0]["broker"] == BROKER
    holding = _holding(db, broker=BROKER)
    assert holding is not None
    assert holding["shares"] == 30
    assert _holding(db, broker=None) is None


def test_openapi_documents_execution_endpoints(client, db):
    doc = client.get("/openapi.json").json()
    assert "/api/v1/buys/{lot_id}/executions" in doc["paths"]
    assert "/api/v1/sales/{sale_id}/executions" in doc["paths"]
    for path in ("/api/v1/buys/{lot_id}/executions",
                 "/api/v1/sales/{sale_id}/executions"):
        assert "post" in doc["paths"][path], path


# ------------------------------------------------------- 買い: 検証エラー


def test_api_buy_execution_over_order_total_is_422_and_posts_nothing(
        client, db):
    _seed_stock(db)
    lot = _buy(client, executed_shares=80,
               executed_date=d(-10).isoformat())
    before = len(_events(db))
    r = _add_buy_execution(client, lot["id"], executed_shares=30)
    assert r.status_code == 422, r.text
    assert len(_events(db)) == before
    assert _buy_row(db, lot["id"])["executed_shares"] == 80
    assert _holding(db)["shares"] == 80


def test_api_buy_execution_on_fully_filled_order_is_422(client, db):
    _seed_stock(db)
    lot = _buy(client, executed_shares=100,
               executed_date=d(-10).isoformat(), status="約定済")
    before = len(_events(db))
    r = _add_buy_execution(client, lot["id"], executed_shares=1)
    assert r.status_code == 422, r.text
    assert len(_events(db)) == before
    assert _buy_row(db, lot["id"])["executed_shares"] == 100
    assert _holding(db)["shares"] == 100


def test_api_buy_execution_future_date_is_422_and_posts_nothing(client, db):
    _seed_stock(db)
    lot = _buy(client)
    r = _add_buy_execution(
        client, lot["id"], executed_date=d(1).isoformat())
    assert r.status_code == 422, r.text
    assert _events(db) == []
    assert _buy_row(db, lot["id"])["executed_shares"] == 0
    assert _holding(db) is None


def test_api_buy_execution_on_cancelled_order_is_409(client, db):
    _seed_stock(db)
    lot = _buy(client, executed_shares=30,
               executed_date=d(-10).isoformat())
    r = client.post(f"/api/v1/buys/{lot['id']}/cancel")
    assert r.status_code == 200, r.text
    before = len(_events(db))
    r = _add_buy_execution(client, lot["id"], executed_shares=10)
    assert r.status_code == 409, r.text
    assert len(_events(db)) == before
    assert _buy_row(db, lot["id"])["executed_shares"] == 30
    assert _holding(db)["shares"] == 30


def test_api_buy_execution_on_legacy_null_row_is_error(client, db):
    # executed_shares が NULL の旧データは約定追加の対象外。
    _seed_stock(db)
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, executed_shares, executed_date)"
        " VALUES ('9999', 'テスト銘柄', 1000, 100, '約定済', '特定',"
        " NULL, %s)",
        (d(-30),),
    )
    db.commit()
    lot_id = db.execute("SELECT id FROM buy_lots").fetchone()["id"]
    r = _add_buy_execution(client, lot_id, executed_shares=10)
    assert r.status_code in (409, 422), r.text
    assert _events(db) == []
    assert _buy_row(db, lot_id)["executed_shares"] is None


# ------------------------------------------------- 買い: 口座区分なし


def test_api_buy_execution_without_account_type_records_without_event(
        client, db):
    _seed_stock(db)
    payload = _buy_payload()
    del payload["account_type"]
    r = client.post("/api/v1/buys", json=payload)
    assert r.status_code == 201, r.text
    lot = r.json()
    r = _add_buy_execution(client, lot["id"], executed_shares=40)
    assert r.status_code == 200, r.text
    assert r.json()["executed_shares"] == 40
    assert r.json()["executed_date"] == d(-5).isoformat()
    assert r.json()["status"] == "一部約定"
    # イベントは生まず、保有にも反映しない。記録だけが進む。
    assert _events(db) == []
    assert _holding(db) is None


def test_api_buy_execution_without_account_type_still_validates_total(
        client, db):
    _seed_stock(db)
    payload = _buy_payload(executed_shares=80,
                           executed_date=d(-10).isoformat())
    del payload["account_type"]
    r = client.post("/api/v1/buys", json=payload)
    assert r.status_code == 201, r.text
    lot = r.json()
    r = _add_buy_execution(client, lot["id"], executed_shares=30)
    assert r.status_code == 422, r.text
    assert _buy_row(db, lot["id"])["executed_shares"] == 80
    assert _events(db) == []


def test_api_buy_execution_without_account_type_still_rejects_future_and_cancelled(
        client, db):
    _seed_stock(db)
    payload = _buy_payload()
    del payload["account_type"]
    r = client.post("/api/v1/buys", json=payload)
    assert r.status_code == 201, r.text
    lot = r.json()
    r = _add_buy_execution(
        client, lot["id"], executed_date=d(1).isoformat(),
        executed_shares=10)
    assert r.status_code == 422, r.text
    assert _buy_row(db, lot["id"])["executed_shares"] == 0
    r = client.post(f"/api/v1/buys/{lot['id']}/cancel")
    assert r.status_code == 200, r.text
    r = _add_buy_execution(client, lot["id"], executed_shares=10)
    assert r.status_code == 409, r.text
    assert _buy_row(db, lot["id"])["executed_shares"] == 0
    assert _events(db) == []


# ------------------------------------------------------- 売り: 基本の進捗


def _seed_filled_buy(client, db, shares=100, price=800, on=-20,
                     code="9999"):
    return _buy(client, code=code, avg_price=price, shares=shares,
                executed_shares=shares,
                executed_date=d(on).isoformat(), status="約定済")


def test_api_sale_execution_posts_same_source_delta_and_profit(client, db):
    _seed_stock(db)
    _seed_filled_buy(client, db)
    sale = _sale(client)
    r = _add_sale_execution(client, sale["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["executed_shares"] == 30
    assert body["executed_date"] == d(-5).isoformat()
    assert body["status"] == "一部約定"
    # 損益はこの約定の時点の平均取得単価800で確定する。
    assert body["profit"] == pytest.approx((1200 - 800) * 30)
    row = _sale_row(db, sale["id"])
    assert row["executed_shares"] == 30
    assert row["executed_date"] == d(-5)
    assert float(row["profit"]) == pytest.approx(12000.0)

    events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert len(events) == 1
    ev = events[0]
    assert ev["event_date"] == d(-5)
    assert ev["delta_shares"] == -30
    assert float(ev["price"]) == 1200.0
    assert ev["source_type"] == "sale"
    assert ev["source_id"] == sale["id"]
    assert ev["account_type"] == "特定"

    holding = _holding(db)
    assert holding["shares"] == 70
    assert float(holding["avg_price"]) == 800.0


def test_api_sale_executions_accumulate_profit_at_each_points_average(
        client, db):
    _seed_stock(db)
    _seed_filled_buy(client, db, shares=100, price=800, on=-30)
    sale = _sale(client)
    r1 = _add_sale_execution(
        client, sale["id"], executed_date=d(-20).isoformat(),
        executed_shares=50, price=1200)
    assert r1.status_code == 200, r1.text
    # (1200-800)*50 = 20000、保有は50株@800。
    assert r1.json()["profit"] == pytest.approx(20000.0)
    # 別の買いが平均取得単価を1300に動かす: 50@800 + 50@1800 = 100株。
    _buy(client, avg_price=1800, shares=50, executed_shares=50,
         executed_date=d(-15).isoformat())
    assert float(_holding(db)["avg_price"]) == pytest.approx(1300.0)
    r2 = _add_sale_execution(
        client, sale["id"], executed_date=d(-10).isoformat(),
        executed_shares=50, price=1500)
    assert r2.status_code == 200, r2.text
    # 2回目はその時点の平均1300で (1500-1300)*50 = 10000 を累計する。
    assert r2.json()["profit"] == pytest.approx(30000.0)
    assert r2.json()["executed_shares"] == 100
    assert r2.json()["executed_date"] == d(-10).isoformat()
    assert r2.json()["status"] == "約定済"
    assert float(_sale_row(db, sale["id"])["profit"]) == pytest.approx(30000.0)
    holding = _holding(db)
    assert holding["shares"] == 50
    assert float(holding["avg_price"]) == pytest.approx(1300.0)
    events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert [ev["delta_shares"] for ev in events] == [-50, -50]
    assert [ev["event_date"] for ev in events] == [d(-20), d(-10)]


# ------------------------------------------------------- 売り: 検証エラー


def test_api_sale_execution_over_order_total_is_422_and_posts_nothing(
        client, db):
    _seed_stock(db)
    _seed_filled_buy(client, db, shares=500, price=800)
    sale = _sale(client, executed_shares=80,
                 executed_date=d(-10).isoformat())
    before = len(_events(db))
    r = _add_sale_execution(client, sale["id"], executed_shares=30)
    assert r.status_code == 422, r.text
    assert len(_events(db)) == before
    assert _sale_row(db, sale["id"])["executed_shares"] == 80
    assert _holding(db)["shares"] == 420


def test_api_sale_execution_on_fully_filled_order_is_422(client, db):
    _seed_stock(db)
    _seed_filled_buy(client, db, shares=200, price=800)
    sale = _sale(client, executed_shares=100,
                 executed_date=d(-10).isoformat())
    before = len(_events(db))
    r = _add_sale_execution(client, sale["id"], executed_shares=1)
    assert r.status_code == 422, r.text
    assert len(_events(db)) == before
    assert _sale_row(db, sale["id"])["executed_shares"] == 100


def test_api_sale_execution_future_date_is_422_and_posts_nothing(client, db):
    _seed_stock(db)
    _seed_filled_buy(client, db)
    sale = _sale(client)
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(1).isoformat())
    assert r.status_code == 422, r.text
    assert [ev for ev in _events(db) if ev["kind"] == "sell"] == []
    assert _sale_row(db, sale["id"])["executed_shares"] == 0
    assert _holding(db)["shares"] == 100


def test_api_sale_execution_on_cancelled_order_is_409(client, db):
    _seed_stock(db)
    _seed_filled_buy(client, db)
    sale = _sale(client, executed_shares=30,
                 executed_date=d(-10).isoformat())
    r = client.post(f"/api/v1/sales/{sale['id']}/cancel")
    assert r.status_code == 200, r.text
    before = len(_events(db))
    r = _add_sale_execution(client, sale["id"], executed_shares=10)
    assert r.status_code == 409, r.text
    assert len(_events(db)) == before
    assert _sale_row(db, sale["id"])["executed_shares"] == 30
    assert _holding(db)["shares"] == 70


def test_api_sale_execution_coverage_uses_derivation_up_to_executed_date(
        client, db):
    # 現在の保有は100株だが、約定日 d(-20) の時点で導出できるのは
    # 先行する買い50株だけなので、80株の約定追加はできない。
    _seed_stock(db)
    _buy(client, avg_price=800, shares=50, executed_shares=50,
         executed_date=d(-30).isoformat(), status="約定済")
    _buy(client, avg_price=800, shares=50, executed_shares=50,
         executed_date=d(-10).isoformat(), status="約定済")
    assert _holding(db)["shares"] == 100
    sale = _sale(client)
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(-20).isoformat(),
        executed_shares=80, price=1200)
    assert r.status_code == 422, r.text
    assert [ev for ev in _events(db) if ev["kind"] == "sell"] == []
    row = _sale_row(db, sale["id"])
    assert row["executed_shares"] == 0
    assert row["profit"] is None
    assert _holding(db)["shares"] == 100


def test_api_sale_execution_coverage_at_date_allows_covered_execution(
        client, db):
    # 約定日 d(-20) の時点では100株あった（その後の基点で現在は
    # 40株に確定）。129d 以降は基点より前の約定追加として選択
    # フローを経て登録できる。
    _seed_stock(db)
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, price, event_date)"
        " VALUES ('9999', '特定', NULL, 'buy', 'buy_lot', 1, 100, 800,"
        " %s)",
        (d(-30),),
    )
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, abs_shares, abs_avg_price, event_date)"
        " VALUES ('9999', '特定', NULL, 'baseline', 'manual', NULL,"
        " 40, 800, %s)",
        (d(-5),),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('9999', '特定', NULL, 800, 40)"
    )
    db.commit()
    sale = _sale(client)
    # 129d の選択フロー: 基点より前の約定追加はまず 409 で選択を
    # 求められ、基点に含まれていると選んで再送すると登録できる。
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(-20).isoformat(),
        executed_shares=80, price=1200)
    assert r.status_code == 409, r.text
    assert [ev for ev in _events(db) if ev["kind"] == "sell"] == []
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(-20).isoformat(),
        executed_shares=80, price=1200, baseline_included=True)
    assert r.status_code == 200, r.text
    assert r.json()["profit"] == pytest.approx((1200 - 800) * 80)
    events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert len(events) == 1
    assert events[0]["delta_shares"] == -80
    assert events[0]["event_date"] == d(-20)
    # 現在の保有は基点が正なので40株のまま。
    assert _holding(db)["shares"] == 40


def test_api_sale_execution_on_legacy_null_row_is_error(client, db):
    _seed_stock(db)
    db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price, sell_shares,"
        " executed_shares, status, account_type, executed_date)"
        " VALUES ('9999', 'テスト銘柄', 800, 1200, 100, NULL, '約定済',"
        " '特定', %s)",
        (d(-30),),
    )
    db.commit()
    sale_id = db.execute("SELECT id FROM sales").fetchone()["id"]
    r = _add_sale_execution(client, sale_id, executed_shares=10)
    assert r.status_code in (409, 422), r.text
    assert _events(db) == []
    assert _sale_row(db, sale_id)["executed_shares"] is None


# ------------------------------------------------- 売り: 口座区分なし


def test_api_sale_execution_without_account_type_records_without_event(
        client, db):
    _seed_stock(db)
    payload = _sale_payload()
    del payload["account_type"]
    r = client.post("/api/v1/sales", json=payload)
    assert r.status_code == 201, r.text
    sale = r.json()
    r = _add_sale_execution(client, sale["id"], executed_shares=40)
    assert r.status_code == 200, r.text
    assert r.json()["executed_shares"] == 40
    assert r.json()["executed_date"] == d(-5).isoformat()
    assert r.json()["status"] == "一部約定"
    assert _events(db) == []
    assert _holding(db) is None


def test_api_sale_execution_without_account_type_still_validates(
        client, db):
    _seed_stock(db)
    payload = _sale_payload(executed_shares=80,
                            executed_date=d(-10).isoformat())
    del payload["account_type"]
    r = client.post("/api/v1/sales", json=payload)
    assert r.status_code == 201, r.text
    sale = r.json()
    r = _add_sale_execution(client, sale["id"], executed_shares=30)
    assert r.status_code == 422, r.text
    r = _add_sale_execution(
        client, sale["id"], executed_date=d(1).isoformat(),
        executed_shares=10)
    assert r.status_code == 422, r.text
    assert _sale_row(db, sale["id"])["executed_shares"] == 80
    assert _events(db) == []


# ------------------------------------------------------------ 画面


def _rows(html):
    return re.findall(r"<tr>.*?</tr>", html, re.S)


def _row_for(html, code):
    for row in _rows(html):
        if f">{code}<" in row or f'">{code}<' in row or code in row:
            return row
    raise AssertionError(f"row for {code} not found")


def test_history_shows_execution_button_on_open_and_partial_rows(client, db):
    _seed_stock(db, "9101")
    _seed_stock(db, "9102")
    _buy(client, code="9101")  # 注文中（約定0）
    _buy(client, code="9102", executed_shares=30,
         executed_date=d(-10).isoformat())  # 一部約定
    html = client.get("/orders-and-stock-events").text
    for code in ("9101", "9102"):
        row = _row_for(html, code)
        assert re.search(
            r'<button type="button"[^>]*>約定を追加</button>', row), code


def test_history_shows_execution_button_on_open_and_partial_sale_rows(
        client, db):
    _seed_stock(db, "9201")
    _seed_stock(db, "9202")
    _seed_filled_buy(client, db, code="9201", shares=100, price=800)
    _seed_filled_buy(client, db, code="9202", shares=100, price=800)
    _sale(client, code="9201")  # 注文中
    _sale(client, code="9202", executed_shares=30,
          executed_date=d(-10).isoformat())  # 一部約定
    # 同じ銘柄コードの買い行（約定済み）が先にマッチしてしまうため、
    # 行の検索は売り表の範囲に限る。
    html = client.get("/orders-and-stock-events").text.split('id="sales"', 1)[1]
    for code in ("9201", "9202"):
        row = _row_for(html, code)
        assert re.search(
            r'<button type="button"[^>]*>約定を追加</button>', row), code


def test_history_hides_execution_button_on_filled_rows(client, db):
    # 是正・第2弾で仕様変更: ボタンは隠さず、常に表示して
    # 使えないものを disabled にする。
    _seed_stock(db, "9301")
    _seed_stock(db, "9302")
    _buy(client, code="9301", executed_shares=100,
         executed_date=d(-10).isoformat(), status="約定済")
    _seed_filled_buy(client, db, code="9302", shares=200, price=800)
    _sale(client, code="9302", executed_shares=100,
          executed_date=d(-10).isoformat())
    html = client.get("/orders-and-stock-events").text
    for code in ("9301", "9302"):
        row = _row_for(html, code)
        assert re.search(
            r'<button type="button"[^>]*disabled[^>]*>約定を追加</button>',
            row), code


def test_history_hides_execution_button_on_cancelled_rows(client, db):
    # 是正・第2弾で仕様変更: 取消済みでもボタンは表示したまま
    # disabled にする。
    _seed_stock(db, "9401")
    _seed_stock(db, "9402")
    buy = _buy(client, code="9401", executed_shares=30,
               executed_date=d(-10).isoformat())
    assert client.post(f"/api/v1/buys/{buy['id']}/cancel").status_code == 200
    _seed_filled_buy(client, db, code="9402", shares=200, price=800)
    sale = _sale(client, code="9402", executed_shares=30,
                 executed_date=d(-10).isoformat())
    assert client.post(
        f"/api/v1/sales/{sale['id']}/cancel").status_code == 200
    html = client.get("/orders-and-stock-events").text
    for code in ("9401", "9402"):
        row = _row_for(html, code)
        assert re.search(
            r'<button type="button"[^>]*disabled[^>]*>約定を追加</button>',
            row), code


def test_history_has_execution_dialog_with_date_shares_price(client, db):
    _seed_stock(db)
    _buy(client)
    html = client.get("/orders-and-stock-events").text
    # 約定追加ダイアログ（部品目録のダイアログ）が存在し、約定日・
    # 約定株数・約定単価の入力欄を持ち、約定追加 API へ送信する。
    assert 'role="dialog"' in html
    dialog = None
    for chunk in re.findall(
            r'<div class="dlg-overlay".*?</form>\s*</div>\s*</div>',
            html, re.S):
        if 'name="price"' in chunk:
            dialog = chunk
            break
    assert dialog is not None
    assert 'name="executed_date"' in dialog
    assert 'name="executed_shares"' in dialog
    assert 'name="price"' in dialog
    assert "/executions" in html
