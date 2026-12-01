"""Issue #129 分割PR 129a レビュー要対応-1 の回帰テスト。

新モデルイベント（event_date を持つ差分イベント）を持つ取引の
取消・削除が、導出（保有の正はイベント列）と証券会社キー
(code, account_type, broker) と整合することを固定する:

- 取消（cancel）: 新モデル取引はロールバックを行わず、cancelled_at
  の記録のみとする（仕様 §3.7「注文の取消し＝未約定分の打切り」の
  先取り）。約定済みの差分イベントは void されず効いたままなので、
  取消後に同一キーへ再登録しても、取り消した取引が導出で
  二重に復活したり消えたりせず、取消直後の保有と導出が一致する。
- 削除（delete）: 新モデル取引は、その取引の差分イベントすべてに
  voided_at を付け、キー単位で再導出して holdings を合わせる
  （仕様 §3.2）。旧方式の「最新のイベントでなければ blocked」という
  順序制約は新モデル分には適用しない。別証券会社のキーには触れない。
- 旧モデルイベント（event_date を持たないイベント）のみの取引も、
  130a で新モデルに統一された: 取消は記録のみ、削除は旧イベント列を
  新モデル形式へ変換して void＋再導出する（詳細は
  test_trade_delete_unify_130a.py）。
"""
import datetime

import pytest

from app.config import JST

TODAY = datetime.datetime.now(JST).date()
BROKER = "テスト証券"
OTHER_BROKER = "他証券"


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


def _seed_stock(db, code="9999"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト銘柄', '東証') ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.commit()


def _seed_broker(db, name):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (name,))
    db.commit()


def _seed_holding(db, code="9999", account_type="特定", broker=None,
                  avg_price=800, shares=100):
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price, shares)"
        " VALUES (%s, %s, %s, %s, %s)",
        (code, account_type, broker, avg_price, shares),
    )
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
        "executed_shares": 100,
        "executed_date": d(-10).isoformat(),
        "status": "約定済",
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
        "executed_shares": 30,
        "executed_date": d(-5).isoformat(),
        "status": "自動",
        "account_type": "特定",
    }
    payload.update(over)
    return payload


def _buy(client, **over):
    r = client.post("/api/v1/buys", json=_buy_payload(**over))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _sale(client, **over):
    r = client.post("/api/v1/sales", json=_sale_payload(**over))
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ------------------------------------------------------- 取消: 新モデル


def test_cancel_new_model_buy_marks_only_and_stays_consistent_on_rebuy(
        client, db):
    _seed_stock(db)
    # 129c: 完全約定した注文は取り消せないため、注文株数を増やして
    # 一部約定の注文にする（約定済みの100株はそのまま）。
    buy_id = _buy(client, shares=200, status="一部約定")
    assert _holding(db)["shares"] == 100

    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200
    assert r.json()["cancelled_at"] is not None
    # ロールバックしない: 約定済みの保有はそのまま残る。
    holding = _holding(db)
    assert holding is not None
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 1000.0
    # reversal イベントは作らず、差分イベントも void しない。
    events = _events(db)
    assert len(events) == 1
    assert events[0]["voided_at"] is None

    # 同一キーへ再登録しても、取り消した取引が導出で復活・消失せず、
    # 取消直後の保有（100株）に新しい約定分だけが積まれる。
    _buy(client, avg_price=2000, executed_shares=50,
         executed_date=d(-5).isoformat())
    holding = _holding(db)
    assert holding["shares"] == 150
    assert float(holding["avg_price"]) == pytest.approx(200000 / 150)


def test_cancel_new_model_sale_marks_only_and_does_not_restore(client, db):
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    sale_id = _sale(client)  # 約定30 -> 70株
    assert _holding(db)["shares"] == 70

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200
    assert r.json()["cancelled_at"] is not None
    # ロールバックしない: 売却済みの状態（70株）のまま。
    holding = _holding(db)
    assert holding["shares"] == 70
    assert float(holding["avg_price"]) == 800.0
    events = _events(db)
    assert [ev["kind"] for ev in events] == ["baseline", "sell"]
    assert all(ev["voided_at"] is None for ev in events)

    # 同一キーへの再登録後も導出は取消直後の状態と一致する。
    _buy(client, avg_price=900, shares=10, executed_shares=10,
         executed_date=d(-3).isoformat())
    holding = _holding(db)
    assert holding["shares"] == 80
    assert float(holding["avg_price"]) == pytest.approx(812.5)


def test_cancel_new_model_buy_not_blocked_by_later_event(client, db):
    # 後のイベントがあっても新モデルの取消は順序制約で blocked に
    # ならない（記録のみ）。
    _seed_stock(db)
    buy1 = _buy(client, shares=200, status="一部約定",
                executed_date=d(-20).isoformat())
    _buy(client, avg_price=1200, executed_date=d(-10).isoformat())
    assert _holding(db)["shares"] == 200

    r = client.post(f"/api/v1/buys/{buy1}/cancel")
    assert r.status_code == 200
    assert r.json()["cancelled_at"] is not None
    assert _holding(db)["shares"] == 200


# ------------------------------------------------------- 削除: 新モデル


def test_delete_new_model_buy_voids_event_and_rebuilds_without_order_limit(
        client, db):
    _seed_stock(db)
    buy1 = _buy(client, executed_date=d(-20).isoformat())
    buy2 = _buy(client, avg_price=1200, executed_date=d(-10).isoformat())
    assert _holding(db)["shares"] == 200

    # 最新のイベントでなくても blocked にならない。
    r = client.delete(f"/api/v1/buys/{buy1}")
    assert r.status_code == 204
    assert db.execute("SELECT * FROM buy_lots WHERE id = %s",
                      (buy1,)).fetchone() is None

    events = {ev["source_id"]: ev for ev in _events(db)}
    assert events[buy1]["voided_at"] is not None
    assert events[buy2]["voided_at"] is None
    # reversal イベントは作らない。
    assert [ev["kind"] for ev in _events(db)] == ["buy", "buy"]

    # 再導出で保有は残った取引（buy2）だけと合う。
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 1200.0

    # カバー判定も導出と一致する: 150株の売りは不足、50株は可。
    r = client.post("/api/v1/sales", json=_sale_payload(
        sell_shares=150, executed_shares=150,
        executed_date=d(-5).isoformat()))
    assert r.status_code == 422
    _sale(client, sell_shares=50, executed_shares=50,
          executed_date=d(-5).isoformat())
    assert _holding(db)["shares"] == 50


def test_delete_new_model_sale_voids_event_and_rebuilds(client, db):
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    sale_id = _sale(client)  # -30 -> 70株
    _buy(client, avg_price=900, shares=10, executed_shares=10,
         executed_date=d(-3).isoformat())  # -> 80株（売りより後のイベント）
    assert _holding(db)["shares"] == 80

    # 売りより後のイベントがあっても blocked にならない。
    r = client.delete(f"/api/v1/sales/{sale_id}")
    assert r.status_code == 204
    assert db.execute("SELECT * FROM sales").fetchall() == []

    sell_events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert len(sell_events) == 1
    assert sell_events[0]["voided_at"] is not None
    assert [ev["kind"] for ev in _events(db)] == ["baseline", "sell", "buy"]

    # 再導出: 基点100株 + 買い10株 = 110株。
    holding = _holding(db)
    assert holding["shares"] == 110
    assert float(holding["avg_price"]) == pytest.approx(89000 / 110)


def test_delete_cancelled_new_model_buy_voids_event(client, db):
    # 取消（記録のみ）の後に削除したら、差分イベントが void され、
    # 保有からも消える（削除は §3.2 の void で表す）。
    _seed_stock(db)
    buy_id = _buy(client, shares=200, status="一部約定")
    assert client.post(f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    assert _holding(db)["shares"] == 100

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204
    assert _holding(db) is None
    events = _events(db)
    assert len(events) == 1
    assert events[0]["voided_at"] is not None


def test_delete_new_model_buy_does_not_touch_other_broker(client, db):
    _seed_stock(db)
    _seed_broker(db, BROKER)
    _seed_broker(db, OTHER_BROKER)
    buy_a = _buy(client, broker=BROKER)
    buy_b = _buy(client, broker=OTHER_BROKER, avg_price=2000,
                 shares=100, executed_shares=50, status="一部約定")
    assert _holding(db, broker=BROKER)["shares"] == 100
    assert _holding(db, broker=OTHER_BROKER)["shares"] == 50

    r = client.delete(f"/api/v1/buys/{buy_a}")
    assert r.status_code == 204
    # 削除した証券会社のキーは消え、別証券会社の行は巻き込まれない。
    assert _holding(db, broker=BROKER) is None
    holding_b = _holding(db, broker=OTHER_BROKER)
    assert holding_b["shares"] == 50
    assert float(holding_b["avg_price"]) == 2000.0
    events = {ev["source_id"]: ev for ev in _events(db)}
    assert events[buy_a]["voided_at"] is not None
    assert events[buy_b]["voided_at"] is None

    # 別証券会社の取消も、そのキーの保有を巻き込まない（記録のみ）。
    r = client.post(f"/api/v1/buys/{buy_b}/cancel")
    assert r.status_code == 200
    assert _holding(db, broker=OTHER_BROKER)["shares"] == 50


# ------------------------------------------------------- 旧モデル: 130a で統一


def _seed_legacy_buy(db, shares=100, avg_price=1000, status="約定済"):
    """旧モデルイベント（event_date なし）だけを持つ買いを直接積む。"""
    _seed_stock(db)
    lot = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type) VALUES ('9999', 'テスト銘柄', %s, %s, %s,"
        " '特定') RETURNING *",
        (avg_price, shares, status),
    ).fetchone()
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', '特定', %s, %s)",
        (avg_price, shares),
    )
    db.execute(
        "INSERT INTO holding_events(code, account_type, kind,"
        " source_type, source_id, delta_shares, shares_before,"
        " shares_after, avg_price_before, avg_price_after)"
        " VALUES ('9999', '特定', 'buy', 'buy_lot', %s, %s, 0, %s,"
        " NULL, %s)",
        (lot["id"], shares, shares, avg_price),
    )
    db.commit()
    return lot["id"]


def test_cancel_legacy_only_buy_marks_only(client, db):
    # 130a: 旧モデルの取消も新モデルと同じく記録のみに統一された。
    # 129c: executed_shares が NULL の旧行は保存状態が「約定済」なら
    # 完全約定として取り消せないため、確認は一部約定の旧行で行う。
    buy_id = _seed_legacy_buy(db, status="一部約定")
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200
    assert r.json()["cancelled_at"] is not None
    # 巻き戻さない: 約定済みの保有はそのまま残る。
    holding = _holding(db)
    assert holding is not None
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 1000.0
    # reversal イベントは作らず、元のイベントも void しない。
    events = _events(db)
    assert [ev["kind"] for ev in events] == ["buy"]
    assert events[0]["voided_at"] is None


def test_delete_legacy_only_buy_converts_and_voids(client, db):
    # 130a: 旧モデルの削除は、旧イベント行を新モデル形式へ書き換えて
    # void し、再導出する（reversal イベントは作らない）。
    # 最終的な保有（消える）は従来のロールバックと同じ。
    buy_id = _seed_legacy_buy(db)
    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204
    assert _holding(db) is None
    events = _events(db)
    assert len(events) == 1
    assert events[0]["kind"] == "buy"
    assert events[0]["event_date"] is not None
    assert events[0]["voided_at"] is not None
