"""Issue #130 分割PR 130a: 旧モデルの取消・削除を新モデルに統一する。

対象は、旧方式の連動イベント（event_date が NULL の holding_events）
だけを持つ取引（旧モデル取引）。このPRで定義する振る舞い:

1. 取消: 旧モデルでも新モデルと同じく「記録のみ」に統一する。
   cancelled_at を立てるだけで、保有（株数・平均取得単価）は
   変わらず、約定済みの分は保有に残り、巻き戻しイベント
   （kind="cancel" の reversal）は作らない。後の保有変更が
   あっても blocked（409）にならない。409 は「取消済み」と
   「完全約定」の場合だけ。
2. 削除: 旧モデルでも順序制約なしに常に成功し（409 blocked は
   返らない）、結果は「その取引が無かったものとして再導出した
   保有」と一致する。後の変更（別の旧取引・手動追加・インポート・
   取消済みの取引の約定分）は保持される。
3. 旧モデルで既に巻き戻し済み（取消イベントで打ち消された）
   取引の削除は、保有を変えずにレコードだけが消える。
4. 取消済み（記録のみ取消）の旧モデル取引の削除は、その取引の
   分だけ保有から差し引かれる（取消で残った約定分が消える）。
5. 新モデルの開始基点とその後の差分があるキーで旧モデル取引を
   削除すると、開始基点がその取引の分だけ差し引かれたものとして
   再導出され、基点より後の差分はそのまま効く。
6. broker が異なる同じ銘柄・口座区分の保有行やイベントは、
   旧モデルの削除・取消で一切変わらない。
7. 口座区分なし（連動しない）履歴の削除・取消は従来どおり
   （保有に触れない）。
8. 新モデルの取引の削除・取消は従来どおり（回帰ガード）。

旧モデル状態の作り方は test_trade_cancel_delete_129a.py の
_seed_legacy_buy と同じ流儀（取引行・保有行・event_date なしの
連動イベントを直接積む）。手動追加の後の変更は、現行の手動
イベント（kind="add", source_type="manual", event_date なし）
と同じ形のフィクスチャで積む。インポートの後の変更は実際の
インポートAPI（131a の基点設置）で作る。

Red の確認（想定）: 現行実装では旧モデルの取消・削除は旧
ロールバック（_rollback_plan / _apply_reversal）で処理され、
後の変更があると blocked になり、単独でも保有が巻き戻る。
そのため 1・2・4・5・6 のテストは失敗し、3・7・8 と取消の
409（完全約定・再取消）のガードは合格するのが正しい Red。
"""
import datetime
from decimal import Decimal

import pytest

from app.config import JST

TODAY = datetime.datetime.now(JST).date()
BROKER = "テスト証券"
OTHER_BROKER = "他証券"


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


def _seed_broker(db, name):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (name,))
    db.commit()


def _holding(db, code="9999", account_type="特定", broker=None):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id",
        (code,),
    ).fetchall()


def _state(db, code="9999", account_type="特定", broker=None):
    holding = _holding(db, code, account_type, broker)
    if holding is None:
        return (0, None)
    return (holding["shares"], holding["avg_price"])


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


def _after_buy(before, delta, price):
    shares, avg = before
    new_shares = shares + delta
    if new_shares == 0:
        return (0, None)
    total = Decimal(shares) * avg if avg is not None else Decimal(0)
    total += Decimal(delta) * Decimal(str(price))
    return (new_shares, total / Decimal(new_shares))


def _record_legacy_event(db, *, kind, source_type, source_id, delta,
                         before, after, broker=None, reverses=None,
                         code="9999", account_type="特定"):
    """event_date を持たない（旧モデル）イベントを1件積む。"""
    row = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, shares_before,"
        " shares_after, avg_price_before, avg_price_after,"
        " reverses_event_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (code, account_type, broker, kind, source_type, source_id,
         delta, before[0], after[0], before[1], after[1], reverses),
    ).fetchone()
    return row["id"]


def _legacy_buy(db, *, order_shares=100, executed=100, avg_price=1000,
                status=None, broker=None, code="9999",
                account_type="特定"):
    """旧モデルイベントだけを持つ買いを直接積み、保有も連動させる。"""
    _seed_stock(db, code)
    if status is None:
        status = "約定済" if executed >= order_shares else "一部約定"
    before = _state(db, code, account_type, broker)
    after = _after_buy(before, executed, avg_price)
    lot = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, broker, executed_shares)"
        " VALUES (%s, 'テスト銘柄', %s, %s, %s, %s, %s, %s) RETURNING *",
        (code, avg_price, order_shares, status, account_type, broker,
         executed),
    ).fetchone()
    _set_holding(db, after[0], after[1], code, account_type, broker)
    _record_legacy_event(
        db, kind="buy", source_type="buy_lot", source_id=lot["id"],
        delta=executed, before=before, after=after, broker=broker,
        code=code, account_type=account_type)
    db.commit()
    return lot["id"]


def _legacy_sale(db, *, sell_shares=100, executed=30, buy_price=800,
                 sell_price=1200, status=None, broker=None,
                 code="9999", account_type="特定"):
    """旧モデルイベントだけを持つ売りを直接積み、保有も連動させる。"""
    _seed_stock(db, code)
    if status is None:
        status = "約定済" if executed >= sell_shares else "一部約定"
    before = _state(db, code, account_type, broker)
    remaining = before[0] - executed
    after = (remaining, before[1]) if remaining else (0, None)
    sale = db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price,"
        " sell_shares, executed_shares, profit, status, account_type,"
        " broker) VALUES (%s, 'テスト銘柄', %s, %s, %s, %s, %s, %s,"
        " %s, %s) RETURNING *",
        (code, buy_price, sell_price, sell_shares, executed,
         (sell_price - buy_price) * executed, status, account_type,
         broker),
    ).fetchone()
    _set_holding(db, after[0], after[1], code, account_type, broker)
    _record_legacy_event(
        db, kind="sell", source_type="sale", source_id=sale["id"],
        delta=-executed, before=before, after=after, broker=broker,
        code=code, account_type=account_type)
    db.commit()
    return sale["id"]


def _seed_holding_row(db, shares=100, avg_price=800, broker=None,
                      code="9999", account_type="特定"):
    """イベントを持たない保有行だけを置く（旧データの初期状態）。"""
    _seed_stock(db, code)
    _set_holding(db, shares, avg_price, code, account_type, broker)
    db.commit()


def _manual_add(db, *, shares=50, avg_price=2000, code="9999",
                account_type="特定", broker=None):
    """手動追加の後の変更を、現行の手動イベントと同じ形で積む。"""
    before = _state(db, code, account_type, broker)
    after = _after_buy(before, shares, avg_price)
    _set_holding(db, after[0], after[1], code, account_type, broker)
    _record_legacy_event(
        db, kind="add", source_type="manual", source_id=None,
        delta=shares, before=before, after=after, broker=broker,
        code=code, account_type=account_type)
    db.commit()


def _seed_rolled_back_legacy_buy(db, *, order_shares=200, executed=100,
                                 avg_price=1000):
    """取消イベントで既に巻き戻し済みの旧モデル買い（履歴データ）。

    130a 以前の取消が残した状態: 買いイベントを打ち消す
    kind="cancel" の reversal があり、cancelled_at が立ち、
    保有は巻き戻って消えている。
    """
    lot_id = _legacy_buy(db, order_shares=order_shares,
                         executed=executed, avg_price=avg_price)
    buy_event = [ev for ev in _events(db)
                 if ev["source_id"] == lot_id and ev["kind"] == "buy"][0]
    before = (executed, Decimal(str(avg_price)))
    _set_holding(db, 0, None)
    _record_legacy_event(
        db, kind="cancel", source_type="buy_lot", source_id=lot_id,
        delta=-executed, before=before, after=(0, None),
        reverses=buy_event["id"])
    db.execute(
        "UPDATE buy_lots SET cancelled_at = now() WHERE id = %s",
        (lot_id,))
    db.commit()
    return lot_id


def _buy_row(db, lot_id):
    return db.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)).fetchone()


def _sale_row(db, sale_id):
    return db.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)).fetchone()


def _assert_holding(db, shares, avg_price=None, broker=None,
                    code="9999", account_type="特定"):
    holding = _holding(db, code, account_type, broker)
    if shares == 0:
        assert holding is None
        return
    assert holding is not None
    assert holding["shares"] == shares
    if avg_price is not None:
        assert float(holding["avg_price"]) == pytest.approx(avg_price)


# ------------------------------------------------------- 新モデル (API)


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


def _buy_api(client, **over):
    r = client.post("/api/v1/buys", json=_buy_payload(**over))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _sale_api(client, **over):
    r = client.post("/api/v1/sales", json=_sale_payload(**over))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _import_baseline(client, db, shares=50, avg_price=2000,
                     on=None):
    """実際のインポートAPI（131a の基点設置）で基点を置く。

    基点は (code, 口座, broker) キーへの絶対値の設置なので、
    対象の旧モデル買いと同じ broker のキーに置く。基点の
    発生日 `on` は呼び出し側が買いの日付との前後関係を決めて
    渡す（基点より後の差分は基点の上に効き、基点以前の差分は
    基点に吸収される）。
    """
    _seed_broker(db, BROKER)
    text = (
        "コード,口座,平均取得単価,株数\n"
        f"9999,特定,{avg_price},{shares}\n"
    )
    r = client.post(
        "/api/v1/holdings/import",
        files={"file": ("holdings.csv", text.encode("utf-8"),
                        "text/csv")},
        data={
            "code_col": "コード",
            "account_type_col": "口座",
            "avg_price_col": "平均取得単価",
            "shares_col": "株数",
            "broker": BROKER,
            "as_of_kind": "date",
            "as_of_date": on.isoformat(),
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1, r.text


# ------------------------------------------- 1. 取消: 記録のみに統一


def test_cancel_legacy_buy_marks_only_and_keeps_executed_shares(
        client, db):
    buy_id = _legacy_buy(db, order_shares=200, executed=100,
                         avg_price=1000)
    _assert_holding(db, 100, 1000)

    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    # 巻き戻さない: 約定済みの100株は保有に残る。
    _assert_holding(db, 100, 1000)
    # 巻き戻しイベントは作らず、元のイベントも void しない。
    events = _events(db)
    assert [ev["kind"] for ev in events] == ["buy"]
    assert events[0]["voided_at"] is None


def test_cancel_legacy_sale_marks_only_and_keeps_executed_shares_sold(
        client, db):
    _seed_holding_row(db, shares=100, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)  # -> 70株
    _assert_holding(db, 70, 800)

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    # 巻き戻さない: 売却済みの状態（70株）のまま。
    _assert_holding(db, 70, 800)
    events = _events(db)
    assert [ev["kind"] for ev in events] == ["sell"]
    assert events[0]["voided_at"] is None


def test_cancel_legacy_buy_not_blocked_by_later_legacy_buy(client, db):
    buy1 = _legacy_buy(db, order_shares=200, executed=100,
                       avg_price=1000)
    _legacy_buy(db, executed=100, avg_price=1200)
    _assert_holding(db, 200, 1100)

    # 後の保有変更があっても取消は blocked にならない。
    r = client.post(f"/api/v1/buys/{buy1}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    _assert_holding(db, 200, 1100)


def test_cancel_legacy_sale_not_blocked_by_later_legacy_buy(client, db):
    _seed_holding_row(db, shares=100, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)  # -> 70株
    _legacy_buy(db, executed=10, avg_price=900)  # -> 80株
    _assert_holding(db, 80, 812.5)

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    _assert_holding(db, 80, 812.5)


def test_cancel_legacy_buy_not_blocked_by_later_manual_add(client, db):
    buy_id = _legacy_buy(db, order_shares=200, executed=100,
                         avg_price=1000)
    _manual_add(db, shares=50, avg_price=2000)  # -> 150株
    _assert_holding(db, 150, 200000 / 150)

    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    _assert_holding(db, 150, 200000 / 150)


def test_cancel_fully_executed_legacy_buy_is_409(client, db):
    # 完全約定の旧モデル買いも取消できない（409 は従来どおり）。
    buy_id = _legacy_buy(db, executed=100, avg_price=1000)
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 409, r.text
    assert _buy_row(db, buy_id)["cancelled_at"] is None
    _assert_holding(db, 100, 1000)


def test_recancel_legacy_buy_is_409(client, db):
    buy_id = _legacy_buy(db, order_shares=200, executed=100)
    assert client.post(
        f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 409, r.text


# ------------------------------------------- 2. 削除: 順序制約なし


def test_delete_legacy_buy_with_later_legacy_buy_rederives_holding(
        client, db):
    buy1 = _legacy_buy(db, executed=100, avg_price=1000)
    _legacy_buy(db, executed=100, avg_price=1200)
    _assert_holding(db, 200, 1100)

    # 最新のイベントでなくても blocked にならず 204。
    r = client.delete(f"/api/v1/buys/{buy1}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy1) is None
    # buy1 が無かったものとして再導出: buy2 の分だけが残る。
    _assert_holding(db, 100, 1200)


def test_delete_legacy_sale_with_later_legacy_buy_rederives_holding(
        client, db):
    _seed_holding_row(db, shares=100, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)  # -> 70株
    _legacy_buy(db, executed=10, avg_price=900)  # -> 80株
    _assert_holding(db, 80, 812.5)

    r = client.delete(f"/api/v1/sales/{sale_id}")
    assert r.status_code == 204, r.text
    assert _sale_row(db, sale_id) is None
    # 売りが無かったものとして再導出: 基の100株 + 買い10株。
    _assert_holding(db, 110, 89000 / 110)


def test_delete_legacy_buy_with_later_manual_add_preserves_manual_part(
        client, db):
    buy_id = _legacy_buy(db, executed=100, avg_price=1000)
    _manual_add(db, shares=50, avg_price=2000)  # -> 150株
    _assert_holding(db, 150, 200000 / 150)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    # 手動追加の分だけが残る。
    _assert_holding(db, 50, 2000)


def test_delete_legacy_buy_with_later_import_preserves_imported_part(
        client, db):
    # シナリオの前提（基点設置への書き換えに伴い明示する）:
    # - 旧モデルの買いは broker=BROKER のキーに置く。インポートの
    #   基点も同じキーに置く（キーが違えば別の保有になる）。
    # - 旧モデルの買いには約定日が無く、新モデルへの変換では
    #   イベントの記録日（今日）が買いの日付になる。
    # - 基点の発生日はその前日とする。基点（前日時点の実績
    #   50株@2000）より後の差分である買いは基点の上に効くので、
    #   インポート後の保有は 50株 + 買い100株 = 150株になる。
    buy_id = _legacy_buy(db, executed=100, avg_price=1000,
                         broker=BROKER)
    _import_baseline(client, db, shares=50, avg_price=2000,
                     on=d(-1))
    _assert_holding(db, 150, 200000 / 150, broker=BROKER)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    # インポートで置いた基点の分だけが残る。
    _assert_holding(db, 50, 2000, broker=BROKER)


def test_delete_legacy_buy_preserves_later_cancelled_trade_effect(
        client, db):
    buy1 = _legacy_buy(db, executed=100, avg_price=1000)
    buy2 = _legacy_buy(db, order_shares=200, executed=100,
                       avg_price=1200)
    _assert_holding(db, 200, 1100)

    # 後の取引の取消は記録のみ: 約定分は保有に残る。
    r = client.post(f"/api/v1/buys/{buy2}/cancel")
    assert r.status_code == 200, r.text
    _assert_holding(db, 200, 1100)

    r = client.delete(f"/api/v1/buys/{buy1}")
    assert r.status_code == 204, r.text
    # 取消済み取引の約定分だけが残る。
    _assert_holding(db, 100, 1200)


def test_delete_legacy_sale_alone_restores_holding(client, db):
    # 後の変更がない旧モデル売りの削除は従来どおり元に戻る。
    _seed_holding_row(db, shares=100, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)
    _assert_holding(db, 70, 800)

    r = client.delete(f"/api/v1/sales/{sale_id}")
    assert r.status_code == 204, r.text
    assert _sale_row(db, sale_id) is None
    _assert_holding(db, 100, 800)


# ------------------------------------------- 3. 巻き戻し済みの削除


def test_delete_rolled_back_legacy_buy_only_removes_record(client, db):
    buy_id = _seed_rolled_back_legacy_buy(db)
    _assert_holding(db, 0)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy_id) is None
    # 保有は変わらない（二重に巻き戻らない）。
    _assert_holding(db, 0)


def test_delete_rolled_back_legacy_buy_keeps_readded_holding(
        client, db):
    buy_id = _seed_rolled_back_legacy_buy(db)
    _manual_add(db, shares=50, avg_price=500)  # 巻き戻し後に再登録
    _assert_holding(db, 50, 500)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy_id) is None
    _assert_holding(db, 50, 500)


# ------------------------------------------- 4. 取消済み（記録のみ）の削除


def test_delete_record_only_cancelled_legacy_buy_subtracts_its_effect(
        client, db):
    buy_id = _legacy_buy(db, order_shares=200, executed=100,
                         avg_price=1000)
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200, r.text
    # 取消は記録のみなので、削除前は約定分が保有に残っている。
    _assert_holding(db, 100, 1000)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy_id) is None
    # 削除でその取引の分だけ差し引かれる。
    _assert_holding(db, 0)


def test_delete_record_only_cancelled_legacy_sale_restores_its_effect(
        client, db):
    _seed_holding_row(db, shares=100, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)  # -> 70株
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    _assert_holding(db, 70, 800)

    r = client.delete(f"/api/v1/sales/{sale_id}")
    assert r.status_code == 204, r.text
    assert _sale_row(db, sale_id) is None
    # 削除で売りの分だけ戻る。
    _assert_holding(db, 100, 800)


# ------------------------------------------- 5. 新モデル混在キーの削除


def test_delete_legacy_buy_in_mixed_key_adjusts_starting_baseline(
        client, db):
    # 基の保有100株@800（イベントなし）に旧モデルの買い100株@1000。
    _seed_holding_row(db, shares=100, avg_price=800)
    buy_id = _legacy_buy(db, executed=100, avg_price=1000)
    _assert_holding(db, 200, 900)

    # 新モデルの買い: 開始基点（200株@900）が置かれ、差分+50株。
    _buy_api(client, avg_price=2000, shares=50, executed_shares=50,
             executed_date=d(-5).isoformat())
    _assert_holding(db, 250, 1120)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    # 開始基点は旧モデルの買い分を除いた100株@800 になり、
    # 基点より後の差分（+50株@2000）はそのまま効く。
    _assert_holding(db, 150, 1200)


def test_delete_legacy_sale_in_mixed_key_adjusts_starting_baseline(
        client, db):
    _seed_holding_row(db, shares=200, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)  # -> 170株
    _assert_holding(db, 170, 800)

    # 新モデルの買い: 開始基点（170株@800）+ 差分10株@900。
    _buy_api(client, avg_price=900, shares=10, executed_shares=10,
             executed_date=d(-3).isoformat())
    _assert_holding(db, 180, 145000 / 180)

    r = client.delete(f"/api/v1/sales/{sale_id}")
    assert r.status_code == 204, r.text
    # 開始基点は売りの分が戻った200株@800 になり、差分はそのまま。
    _assert_holding(db, 210, 169000 / 210)


# ------------------------------------------- 6. 証券会社の分離


def test_delete_legacy_buy_does_not_touch_other_broker(client, db):
    _seed_broker(db, BROKER)
    _seed_broker(db, OTHER_BROKER)
    buy_a = _legacy_buy(db, executed=100, avg_price=1000,
                        broker=BROKER)
    _legacy_buy(db, executed=50, avg_price=2000, broker=OTHER_BROKER)
    _assert_holding(db, 100, 1000, broker=BROKER)
    _assert_holding(db, 50, 2000, broker=OTHER_BROKER)

    # 別証券会社のイベントが後ろにあっても blocked にならない。
    r = client.delete(f"/api/v1/buys/{buy_a}")
    assert r.status_code == 204, r.text
    _assert_holding(db, 0, broker=BROKER)
    _assert_holding(db, 50, 2000, broker=OTHER_BROKER)


def test_cancel_legacy_buy_does_not_touch_other_broker(client, db):
    _seed_broker(db, BROKER)
    _seed_broker(db, OTHER_BROKER)
    buy_a = _legacy_buy(db, order_shares=200, executed=100,
                        avg_price=1000, broker=BROKER)
    _legacy_buy(db, executed=50, avg_price=2000, broker=OTHER_BROKER)

    r = client.post(f"/api/v1/buys/{buy_a}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    # 取消した証券会社の保有も（記録のみ）、別証券会社も変わらない。
    _assert_holding(db, 100, 1000, broker=BROKER)
    _assert_holding(db, 50, 2000, broker=OTHER_BROKER)


# ------------------------------------------- 7. 連動しない履歴（ガード）


def _insert_unlinked_buy(db):
    row = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " executed_shares) VALUES ('9999', 'テスト銘柄', 1000, 100,"
        " '約定済', 100) RETURNING *",
    ).fetchone()
    db.commit()
    return row["id"]


def _insert_unlinked_sale(db, *, executed=30, status="一部約定"):
    row = db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price,"
        " sell_shares, executed_shares, status)"
        " VALUES ('9999', 'テスト銘柄', 800, 1200, 100, %s, %s)"
        " RETURNING *",
        (executed, status),
    ).fetchone()
    db.commit()
    return row["id"]


def test_delete_unlinked_buy_touches_no_holding(client, db):
    _seed_stock(db)
    buy_id = _insert_unlinked_buy(db)
    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy_id) is None
    assert db.execute("SELECT * FROM holdings").fetchall() == []
    assert _events(db) == []


def test_delete_unlinked_sale_touches_no_holding(client, db):
    _seed_stock(db)
    sale_id = _insert_unlinked_sale(db)
    r = client.delete(f"/api/v1/sales/{sale_id}")
    assert r.status_code == 204, r.text
    assert _sale_row(db, sale_id) is None
    assert db.execute("SELECT * FROM holdings").fetchall() == []
    assert _events(db) == []


def test_cancel_unlinked_sale_marks_only(client, db):
    _seed_stock(db)
    sale_id = _insert_unlinked_sale(db)
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    assert db.execute("SELECT * FROM holdings").fetchall() == []
    assert _events(db) == []


# ------------------------------------------- 8. 新モデルの回帰ガード


def test_delete_new_model_buy_still_voids_and_rebuilds(client, db):
    _seed_stock(db)
    buy1 = _buy_api(client, executed_date=d(-20).isoformat())
    _buy_api(client, avg_price=1200, executed_date=d(-10).isoformat())
    _assert_holding(db, 200, 1100)

    r = client.delete(f"/api/v1/buys/{buy1}")
    assert r.status_code == 204, r.text
    _assert_holding(db, 100, 1200)
    events = {ev["source_id"]: ev for ev in _events(db)}
    assert events[buy1]["voided_at"] is not None


def test_cancel_new_model_sale_still_marks_only(client, db):
    _seed_stock(db)
    _seed_holding_row(db, shares=100, avg_price=800)
    sale_id = _sale_api(client)  # 約定30 -> 70株
    _assert_holding(db, 70, 800)

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    _assert_holding(db, 70, 800)
    assert all(ev["voided_at"] is None for ev in _events(db))
# --------------------------------- 5b. 基点より前の差分（要対応-1）
# 開始基点のあるキーで、基点より前に次の差分がある場合でも、
# 導出（derive_state）の意味では開始基点は有効なままである:
# void 済みの差分は存在しないものとして扱われ、not_in_baseline
# の差分は基点の直後に効き、通常の差分は基点に吸収される。
# そのため旧モデル取引の削除は変換経路ではなく基点訂正になり、
# 保有から旧取引分が差し引かれなければならない。


def _seed_pre_baseline_delta(db, *, delta=30, price=1500,
                             not_in_baseline=False, voided=False):
    """開始基点（d(-6) に置かれる）より前の日付 d(-20) の
    新モデル差分を直接積む。保有行は呼び出し側が導出結果に
    合わせる（void・吸収のケースでは導出結果は変わらない）。"""
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, price, event_date,"
        " not_in_baseline, voided_at)"
        " VALUES ('9999', '特定', NULL, 'buy', 'buy_lot', NULL,"
        " %s, %s, %s, %s, CASE WHEN %s THEN now() ELSE NULL END)",
        (delta, price, d(-20), not_in_baseline, voided),
    )
    db.commit()


def _seed_mixed_key_with_starting_baseline(db, client):
    """既存の混在キーの組み立て: 開始基点200株@900 + 差分50株。"""
    _seed_holding_row(db, shares=100, avg_price=800)
    buy_id = _legacy_buy(db, executed=100, avg_price=1000)
    _buy_api(client, avg_price=2000, shares=50, executed_shares=50,
             executed_date=d(-5).isoformat())
    _assert_holding(db, 250, 1120)
    return buy_id


def test_delete_legacy_buy_with_voided_delta_before_baseline(
        client, db):
    buy_id = _seed_mixed_key_with_starting_baseline(db, client)
    # 基点より前に void 済みの新モデル差分がある。導出では
    # 存在しないものとして扱われるため保有は変わらない。
    _seed_pre_baseline_delta(db, voided=True)
    _assert_holding(db, 250, 1120)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy_id) is None
    # 基点訂正で旧取引分が差し引かれる（開始基点100株@800 +
    # 基点より後の差分50株@2000）。
    _assert_holding(db, 150, 1200)


def test_delete_legacy_buy_with_not_in_baseline_delta_before_baseline(
        client, db):
    buy_id = _seed_mixed_key_with_starting_baseline(db, client)
    # 基点より前に not_in_baseline の差分がある。導出では基点の
    # 直後に効くため、保有は 200+30+50=280株になる。
    _seed_pre_baseline_delta(db, not_in_baseline=True)
    _set_holding(db, 280, Decimal(325000) / Decimal(280))
    db.commit()
    _assert_holding(db, 280, 325000 / 280)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy_id) is None
    # 基点訂正で旧取引分が差し引かれる: 基点100株@800 の直後に
    # 印つき差分30株@1500、続いて差分50株@2000 が効く。
    _assert_holding(db, 180, 1250)


def test_delete_legacy_buy_with_absorbed_delta_before_baseline(
        client, db):
    buy_id = _seed_mixed_key_with_starting_baseline(db, client)
    # 基点より前に通常の差分がある。導出では基点に吸収される
    # ため保有は変わらない。
    _seed_pre_baseline_delta(db)
    _assert_holding(db, 250, 1120)

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy_id) is None
    # 基点訂正で旧取引分が差し引かれる（開始基点100株@800 +
    # 基点より後の差分50株@2000）。
    _assert_holding(db, 150, 1200)
