"""Issue #130 分割PR 130c レビュー所見1の回帰テスト:
「基点に含まれていない」(not_in_baseline) 差分があるキーで
実績に合わせる／保有追加をすると、入力した絶対値と導出結果が
ずれる問題。

仕様書 §2: 基点は「その日の終了時点の状態」であり、その日以前の
差分は基点に含まれる側になる。したがって今日の基点を置く時点で
保留中の not_in_baseline 差分 (発生日が今日以前) は、実績に
含まれているはずのものとして基点に含まれる扱いに変わらなければ
ならない。差分イベント自体 (delta・日付・単価) は履歴として
残り、書き換えられない。基点より後の日付の差分と void 済みの
差分は対象外。
"""
import datetime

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
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def _holding(db, code="9999", account_type="特定", broker=BROKER):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _assert_holding(db, shares, avg_price=None):
    holding = _holding(db)
    if shares == 0:
        assert holding is None
        return
    assert holding is not None
    assert holding["shares"] == shares
    if avg_price is not None:
        assert float(holding["avg_price"]) == pytest.approx(avg_price)


def _buy_api(client, **over):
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
    r = client.post("/api/v1/buys", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _align(client, holding_id, **over):
    payload = {"shares": 150, "avg_price": 900}
    payload.update(over)
    return client.post(f"/api/v1/holdings/{holding_id}/align",
                       json=payload)


def _add_holding(client, db, **over):
    # Issue #520: 手動追加は登録済み証券会社の指定が必須。
    _seed_broker(db)
    payload = {
        "code": "9999",
        "broker": BROKER,
        "account_type": "特定",
        "avg_price": 800,
        "shares": 100,
    }
    payload.update(over)
    return client.post("/api/v1/holdings", json=payload)


def _delta_events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s"
        " AND delta_shares IS NOT NULL ORDER BY id",
        (code,),
    ).fetchall()


def _setup_pending_buy(client, db, *, buy_date):
    """100株の基点の後に「基点に含まれていない」買い50株 (500円)
    を登録し、導出が150株・700円の状態を作る。差分イベントを返す。"""
    _seed_stock(db)
    r = _add_holding(client, db, shares=100, avg_price=800)
    assert r.status_code == 201, r.text
    _buy_api(client, broker=BROKER, avg_price=500, shares=50,
             executed_shares=50,
             executed_date=buy_date.isoformat(), baseline_included=False)
    _assert_holding(db, 150, 700)
    deltas = [e for e in _delta_events(db) if e["delta_shares"] == 50]
    assert len(deltas) == 1
    assert deltas[0]["not_in_baseline"]
    return deltas[0]


def _seed_direct_delta(db, *, delta, price, on, not_in_baseline=True,
                       voided=False):
    row = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, price, event_date,"
        " shares_before, shares_after, avg_price_before,"
        " avg_price_after, not_in_baseline, voided_at)"
        " VALUES ('9999', '特定', %s, 'buy', 'buy_lot', NULL,"
        " %s, %s, %s, 0, %s, NULL, %s, %s,"
        " CASE WHEN %s THEN now() END) RETURNING *",
        (BROKER, delta, price, on, delta, price, not_in_baseline,
         voided),
    ).fetchone()
    db.commit()
    return row


# ------------------------------------------------------------ 実績に合わせる


def test_align_with_pending_not_in_baseline_buy_matches_absolute(
        client, db):
    # 再現: 150株が実績として align で 150株・700円を入力しても、
    # 保留中の差分が新しい基点の直後に付け替わって二重に効き、
    # 200株・650円になっていた。
    pending = _setup_pending_buy(client, db, buy_date=d(-3))
    holding = _holding(db)
    r = _align(client, holding["id"], shares=150, avg_price=700)
    assert r.status_code == 204, r.text
    _assert_holding(db, 150, 700)

    # 差分自体は履歴として残り、delta・日付・単価は書き換わらない。
    # 変わるのは「基点に含まれていない」印だけ (基点に含まれる扱い)。
    after = [e for e in _delta_events(db) if e["id"] == pending["id"]]
    assert len(after) == 1
    event = after[0]
    assert event["voided_at"] is None
    assert event["delta_shares"] == 50
    assert event["event_date"] == d(-3)
    assert float(event["price"]) == pytest.approx(500.0)
    assert not event["not_in_baseline"]


def test_align_same_day_not_in_baseline_buy_is_absorbed(client, db):
    # 同日 (今日) の not_in_baseline 差分も、今日の基点は
    # 「その日の終了時点の状態」なので基点に含まれる側になる。
    pending = _setup_pending_buy(client, db, buy_date=TODAY)
    holding = _holding(db)
    r = _align(client, holding["id"], shares=150, avg_price=700)
    assert r.status_code == 204, r.text
    _assert_holding(db, 150, 700)
    after = [e for e in _delta_events(db) if e["id"] == pending["id"]]
    assert len(after) == 1
    assert not after[0]["not_in_baseline"]


# ------------------------------------------------------------ 保有追加


def test_create_holding_with_pending_not_in_baseline_buy_matches_absolute(
        client, db):
    # _place_baseline_on_key を共有する保有追加でも同じずれが
    # 起こっていた。絶対値登録で入力どおりになること。
    pending = _setup_pending_buy(client, db, buy_date=d(-3))
    r = _add_holding(client, db, shares=150, avg_price=700)
    assert r.status_code == 201, r.text
    _assert_holding(db, 150, 700)
    after = [e for e in _delta_events(db) if e["id"] == pending["id"]]
    assert len(after) == 1
    assert after[0]["voided_at"] is None
    assert after[0]["delta_shares"] == 50
    assert not after[0]["not_in_baseline"]


# ------------------------------------------------------------ 対象外の差分


def test_align_leaves_future_and_voided_deltas_untouched(client, db):
    pending = _setup_pending_buy(client, db, buy_date=d(-3))
    # 基点 (今日) より後の日付の差分は基点に含まれない:
    # 印は外れず、基点の後でそのまま効く。
    future = _seed_direct_delta(db, delta=10, price=700, on=d(5))
    # void 済みの差分は導出で無効であり、印も対象外。
    voided = _seed_direct_delta(db, delta=999, price=700, on=d(-3),
                                voided=True)

    holding = _holding(db)
    r = _align(client, holding["id"], shares=150, avg_price=700)
    assert r.status_code == 204, r.text

    events = {e["id"]: e for e in _delta_events(db)}
    assert not events[pending["id"]]["not_in_baseline"]
    assert events[future["id"]]["not_in_baseline"]
    assert events[future["id"]]["event_date"] == d(5)
    assert events[future["id"]]["delta_shares"] == 10
    assert events[voided["id"]]["not_in_baseline"]
    assert events[voided["id"]]["voided_at"] is not None
    # 未来の差分 (+10 @700) は基点の後に効き、void 済みは効かない。
    _assert_holding(db, 160, 700)
