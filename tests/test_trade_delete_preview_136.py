"""Issue #136: 削除の確認ダイアログに再導出の結果を表示する。

仕様は Issue #136 のコメントが正。対象は新設 API
（POST /api/v1/buys/{lot_id}/delete-preview と
POST /api/v1/sales/{sale_id}/delete-preview）と取引履歴画面
（web/app/templates/orders.html）の削除ダイアログの配線:

1. 削除プレビュー API は状態を変えずに、「その取引の差分イベント
   （約定追加の進捗分を含む）をすべて void したと仮定した」導出の
   前後 {shares_before, shares_after, avg_before, avg_after} を返す。
   存在しない取引は 404。
2. 後ろの基点に覆われている取引と、口座区分なし（連動しない）
   取引は before == after。
3. legacy のみの取引:
   (a) 連動イベントが無い場合は before == after、
   (b) 連動イベントがありキーに開始基点が無い場合は
       「変換してから void」した結果、
   (c) キーに開始基点があり未取消の場合は基点が取引の株数分だけ
       補正された結果、
   (d) 既に取消済み（reversed）の場合は before == after。
4. プレビューを呼んでも DB は一切変わらない（holding_events の
   voided_at・行数、holdings、buy_lots / sales）。
5. 一貫性: 代表ケースでプレビューの after は実際の削除後の
   導出状態と一致する。
6. 画面: 買い・売りの削除は、confirm 有効時に delete-preview を
   取得してから確認ダイアログを出す。ダイアログ本文には対象
   （銘柄名・コード・口座区分・証券会社）と
   「保有は ○株（平均取得単価 ○円）→ ○株（○円）に変わります」
   の形が入り、変わらない場合は
   「現在の保有への影響はありません。」が入る。タイトルは
   「買い注文の削除」「売り注文の削除」。
7. 株式イベントの削除ダイアログ: 全キーが同値なら
   「現在の保有への影響はありません。」（句点あり）を出し、
   一部だけ変わる場合は変わるキーだけを表示する。結果ダイアログ
   に対象（種別・銘柄）が含まれる。

旧モデル状態の作り方は test_trade_delete_unify_130a.py の
_seed_legacy_buy と同じ流儀（取引行・保有行・event_date なしの
連動イベントを直接積む）。

Red の確認（想定）: 現行実装に delete-preview エンドポイントが
無いため API テストは 404 で失敗し、画面テストはプレビュー取得・
本文の文言・対象のデータ属性が無いことで失敗する想定。404 を
期待するテストと、削除そのものが残ることを見る回帰ガードは
現行でも合格しうる。
"""
import datetime
import re
from decimal import Decimal

import pytest

from conftest import seed_settings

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
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def _holding(db, code="9999", account_type="特定", broker=None):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _state(db, code="9999", account_type="特定", broker=None):
    holding = _holding(db, code, account_type, broker)
    if holding is None:
        return (0, None)
    return (holding["shares"], holding["avg_price"])


def _assert_state(db, shares, avg_price, **key):
    got_shares, got_avg = _state(db, **key)
    assert got_shares == shares
    if avg_price is None:
        assert got_avg is None
    else:
        assert float(got_avg) == pytest.approx(avg_price)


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


def _seed_holding_row(db, shares=100, avg_price=800, broker=None,
                      code="9999", account_type="特定"):
    _seed_stock(db, code)
    _set_holding(db, shares, avg_price, code, account_type, broker)
    db.commit()


def _events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id",
        (code,),
    ).fetchall()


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


def _import_baseline(client, db, shares=100, avg_price=1000, on=None):
    """実際のインポート API で BROKER のキーに基点を置く。"""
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
            "as_of_date": (on or d(-1)).isoformat(),
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1, r.text


# ------------------------------------------------------------ プレビュー


def _preview_buy(client, lot_id):
    r = client.post(f"/api/v1/buys/{lot_id}/delete-preview")
    assert r.status_code == 200, r.text
    return r.json()


def _preview_sale(client, sale_id):
    r = client.post(f"/api/v1/sales/{sale_id}/delete-preview")
    assert r.status_code == 200, r.text
    return r.json()


def _assert_preview(body, before, after):
    """before / after は (株数, 平均取得単価) 。単価 None は 0 株側。"""
    for key in ("shares_before", "shares_after",
                "avg_before", "avg_after"):
        assert key in body, f"プレビューに {key} がありません: {body!r}"
    assert body["shares_before"] == before[0], body
    assert body["shares_after"] == after[0], body
    for key, expected in (("avg_before", before[1]),
                          ("avg_after", after[1])):
        if expected is None:
            assert body[key] is None, body
        else:
            assert body[key] == pytest.approx(expected), body


def _assert_no_effect(body):
    assert body["shares_before"] == body["shares_after"], body
    before_avg = body["avg_before"]
    after_avg = body["avg_after"]
    if before_avg is None or after_avg is None:
        assert before_avg is None and after_avg is None, body
    else:
        assert after_avg == pytest.approx(before_avg), body


def _snapshot(db):
    """状態不変の照合用に、関係テーブルの全行を文字列化して返す。"""
    snap = {}
    for table in ("holding_events", "holdings", "buy_lots", "sales"):
        rows = db.execute(
            f"SELECT * FROM {table} ORDER BY id").fetchall()
        snap[table] = [
            tuple(sorted((k, str(v)) for k, v in dict(r).items()))
            for r in rows
        ]
    return snap


# ------------------------------------------- 1. 新モデルで導出が変わる


def test_delete_preview_new_buy_voids_all_delta_events(client, db):
    # 約定追加の進捗分も含め、その取引の差分イベントをすべて
    # void した導出になる: 60株@1000 + 進捗40株@1200 = 100株@1080
    # が、削除で 0 株になる。
    _seed_stock(db)
    lot_id = _buy_api(client, shares=200, executed_shares=60,
                      avg_price=1000)
    r = client.post(
        f"/api/v1/buys/{lot_id}/executions",
        json={"executed_date": d(-5).isoformat(),
              "executed_shares": 40, "price": 1200})
    assert r.status_code == 200, r.text
    _assert_state(db, 100, 1080)

    body = _preview_buy(client, lot_id)
    _assert_preview(body, (100, 1080), (0, None))


def test_delete_preview_new_sale_restores_shares(client, db):
    _seed_stock(db)
    _buy_api(client, avg_price=800)
    sale_id = _sale_api(client)
    _assert_state(db, 70, 800)

    body = _preview_sale(client, sale_id)
    _assert_preview(body, (70, 800), (100, 800))


def test_delete_preview_new_sale_with_execution_progress(client, db):
    # 売りも進捗分を含む: 初回30株 + 進捗20株 = 50株売却済みが、
    # 削除で全量戻る。
    _seed_stock(db)
    _buy_api(client, avg_price=800)
    sale_id = _sale_api(client)
    r = client.post(
        f"/api/v1/sales/{sale_id}/executions",
        json={"executed_date": d(-3).isoformat(),
              "executed_shares": 20, "price": 1200})
    assert r.status_code == 200, r.text
    _assert_state(db, 50, 800)

    body = _preview_sale(client, sale_id)
    _assert_preview(body, (50, 800), (100, 800))


# ------------------------------------------- 2. 基点に覆われた取引


def test_delete_preview_buy_covered_by_later_baseline(client, db):
    _seed_stock(db)
    _seed_broker(db)
    lot_id = _buy_api(client, broker=BROKER)
    _import_baseline(client, db, shares=100, avg_price=1000, on=d(-1))
    _assert_state(db, 100, 1000, broker=BROKER)

    body = _preview_buy(client, lot_id)
    _assert_preview(body, (100, 1000), (100, 1000))


def test_delete_preview_sale_covered_by_later_baseline(client, db):
    _seed_stock(db)
    _seed_broker(db)
    _buy_api(client, avg_price=800, broker=BROKER)
    sale_id = _sale_api(client, broker=BROKER)
    _import_baseline(client, db, shares=70, avg_price=800, on=d(-1))
    _assert_state(db, 70, 800, broker=BROKER)

    body = _preview_sale(client, sale_id)
    _assert_preview(body, (70, 800), (70, 800))


# ------------------------------------------- 3. 連動しない取引


def test_delete_preview_unlinked_buy_has_no_effect(client, db):
    _seed_stock(db)
    lot_id = _buy_api(client, account_type=None)
    assert _events(db) == []

    body = _preview_buy(client, lot_id)
    _assert_no_effect(body)


def test_delete_preview_unlinked_sale_has_no_effect(client, db):
    _seed_stock(db)
    sale_id = _sale_api(client, account_type=None)
    assert _events(db) == []

    body = _preview_sale(client, sale_id)
    _assert_no_effect(body)


# ------------------------------------------- 4. 存在しない取引は 404


def test_delete_preview_unknown_buy_is_404(client, db):
    r = client.post("/api/v1/buys/999999/delete-preview")
    assert r.status_code == 404, r.text


def test_delete_preview_unknown_sale_is_404(client, db):
    r = client.post("/api/v1/sales/999999/delete-preview")
    assert r.status_code == 404, r.text


# ------------------------------------------- 5. legacy (a) 連動なし


def _insert_buy_without_event(db):
    row = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, executed_shares)"
        " VALUES ('9999', 'テスト銘柄', 1000, 100, '約定済', '特定', 100)"
        " RETURNING *",
    ).fetchone()
    db.commit()
    return row["id"]


def _insert_sale_without_event(db):
    row = db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price,"
        " sell_shares, executed_shares, status, account_type)"
        " VALUES ('9999', 'テスト銘柄', 800, 1200, 100, 30,"
        " '一部約定', '特定') RETURNING *",
    ).fetchone()
    db.commit()
    return row["id"]


def test_delete_preview_legacy_buy_without_linkage_event(client, db):
    _seed_holding_row(db, shares=100, avg_price=800)
    lot_id = _insert_buy_without_event(db)
    assert _events(db) == []

    body = _preview_buy(client, lot_id)
    _assert_no_effect(body)


def test_delete_preview_legacy_sale_without_linkage_event(client, db):
    _seed_holding_row(db, shares=70, avg_price=800)
    sale_id = _insert_sale_without_event(db)
    assert _events(db) == []

    body = _preview_sale(client, sale_id)
    _assert_no_effect(body)


# ------------------------------------------- 6. legacy (b) 変換して void


def test_delete_preview_legacy_buy_converted_then_voided(client, db):
    buy1 = _legacy_buy(db, executed=100, avg_price=1000)
    _legacy_buy(db, executed=100, avg_price=1200)
    _assert_state(db, 200, 1100)

    body = _preview_buy(client, buy1)
    _assert_preview(body, (200, 1100), (100, 1200))


def test_delete_preview_legacy_sale_converted_then_voided(client, db):
    _seed_holding_row(db, shares=100, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)
    _assert_state(db, 70, 800)

    body = _preview_sale(client, sale_id)
    _assert_preview(body, (70, 800), (100, 800))


# ------------------------------------------- 7. legacy (c) 開始基点の補正


def test_delete_preview_legacy_buy_adjusts_starting_baseline(
        client, db):
    # 130a の混在キーの削除と同じ結果: 開始基点（200株@900）が
    # 旧モデルの買い分を除いた 100株@800 になり、基点より後の
    # 差分（+50株@2000）はそのまま効く。
    _seed_holding_row(db, shares=100, avg_price=800)
    buy_id = _legacy_buy(db, executed=100, avg_price=1000)
    _buy_api(client, avg_price=2000, shares=50, executed_shares=50,
             executed_date=d(-5).isoformat())
    _assert_state(db, 250, 1120)

    body = _preview_buy(client, buy_id)
    _assert_preview(body, (250, 1120), (150, 1200))


def test_delete_preview_legacy_sale_adjusts_starting_baseline(
        client, db):
    _seed_holding_row(db, shares=200, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)
    _buy_api(client, avg_price=900, shares=10, executed_shares=10,
             executed_date=d(-3).isoformat())
    _assert_state(db, 180, 145000 / 180)

    body = _preview_sale(client, sale_id)
    _assert_preview(body, (180, 145000 / 180), (210, 169000 / 210))


# ------------------------------------------- 8. legacy (d) 取消済み


def test_delete_preview_reversed_legacy_buy_has_no_effect(client, db):
    lot_id = _legacy_buy(db, order_shares=200, executed=100,
                         avg_price=1000)
    buy_event = [e for e in _events(db)
                 if e["source_id"] == lot_id and e["kind"] == "buy"][0]
    _set_holding(db, 0, None)
    _record_legacy_event(
        db, kind="cancel", source_type="buy_lot", source_id=lot_id,
        delta=-100, before=(100, Decimal("1000")), after=(0, None),
        reverses=buy_event["id"])
    db.execute(
        "UPDATE buy_lots SET cancelled_at = now() WHERE id = %s",
        (lot_id,))
    db.commit()
    _assert_state(db, 0, None)

    body = _preview_buy(client, lot_id)
    _assert_preview(body, (0, None), (0, None))


def test_delete_preview_reversed_legacy_sale_has_no_effect(client, db):
    _seed_holding_row(db, shares=100, avg_price=800)
    sale_id = _legacy_sale(db, executed=30)
    sale_event = [e for e in _events(db)
                  if e["source_id"] == sale_id and e["kind"] == "sell"][0]
    _set_holding(db, 100, 800)
    _record_legacy_event(
        db, kind="cancel", source_type="sale", source_id=sale_id,
        delta=30, before=(70, Decimal("800")),
        after=(100, Decimal("800")), reverses=sale_event["id"])
    db.execute(
        "UPDATE sales SET cancelled_at = now() WHERE id = %s",
        (sale_id,))
    db.commit()
    _assert_state(db, 100, 800)

    body = _preview_sale(client, sale_id)
    _assert_preview(body, (100, 800), (100, 800))


# ------------------------------------------- 9. プレビューは状態を変えない


def test_delete_preview_new_buy_changes_nothing(client, db):
    _seed_stock(db)
    lot_id = _buy_api(client)
    before = _snapshot(db)

    _preview_buy(client, lot_id)

    assert _snapshot(db) == before


def test_delete_preview_legacy_buy_changes_nothing(client, db):
    # 変換経路を通る legacy 買いでも、プレビューは変換を書き込まない。
    buy1 = _legacy_buy(db, executed=100, avg_price=1000)
    _legacy_buy(db, executed=100, avg_price=1200)
    before = _snapshot(db)

    _preview_buy(client, buy1)

    assert _snapshot(db) == before


def test_delete_preview_legacy_baseline_buy_changes_nothing(client, db):
    # 基点補正経路を通る legacy 買いでも、基点補正は書き込まない。
    _seed_holding_row(db, shares=100, avg_price=800)
    buy_id = _legacy_buy(db, executed=100, avg_price=1000)
    _buy_api(client, avg_price=2000, shares=50, executed_shares=50,
             executed_date=d(-5).isoformat())
    before = _snapshot(db)

    _preview_buy(client, buy_id)

    assert _snapshot(db) == before


def test_delete_preview_sale_changes_nothing(client, db):
    _seed_stock(db)
    _buy_api(client, avg_price=800)
    sale_id = _sale_api(client)
    before = _snapshot(db)

    _preview_sale(client, sale_id)

    assert _snapshot(db) == before


# ------------------------------------------- 10. 実際の削除との一貫性


def _assert_matches_actual_delete_buy(client, db, lot_id, **key):
    body = _preview_buy(client, lot_id)
    r = client.delete(f"/api/v1/buys/{lot_id}")
    assert r.status_code == 204, r.text
    shares, avg = _state(db, **key)
    assert shares == body["shares_after"]
    if body["avg_after"] is None:
        assert avg is None
    else:
        assert float(avg) == pytest.approx(body["avg_after"])


def test_delete_preview_matches_actual_delete_new_buy(client, db):
    _seed_stock(db)
    lot_id = _buy_api(client)
    _buy_api(client, avg_price=1200, executed_date=d(-5).isoformat())
    _assert_matches_actual_delete_buy(client, db, lot_id)


def test_delete_preview_matches_actual_delete_legacy_buy(client, db):
    buy1 = _legacy_buy(db, executed=100, avg_price=1000)
    _legacy_buy(db, executed=100, avg_price=1200)
    _assert_matches_actual_delete_buy(client, db, buy1)


def test_delete_preview_matches_actual_delete_covered_buy(client, db):
    _seed_stock(db)
    _seed_broker(db)
    lot_id = _buy_api(client, broker=BROKER)
    _import_baseline(client, db, shares=100, avg_price=1000, on=d(-1))
    _assert_matches_actual_delete_buy(client, db, lot_id, broker=BROKER)


# ------------------------------------------------------------ 画面の配線


def _delete_handler(page):
    start = page.index("closest('[data-del]')")
    return page[start:start + 6000]


def _stock_event_delete_js(page):
    start = page.index("[data-stock-event-del]")
    return page[start:]


def _delete_button_tags(page):
    return re.findall(r"<button[^>]*data-del[^>]*>", page)


def _seed_history_rows_with_broker(client, db):
    seed_settings(db)
    _seed_stock(db)
    _seed_broker(db)
    _buy_api(client, broker=BROKER)
    _sale_api(client, broker=BROKER)


def test_history_delete_fetches_preview_before_confirm(client, db):
    _seed_history_rows_with_broker(client, db)
    js = _delete_handler(client.get("/orders-and-stock-events").text)
    # Issue #295: confirm_dialogs_enabled was abolished (always on).
    assert "CONFIRM_DIALOGS_ENABLED" not in js
    assert "delete-preview" in js, "削除前に delete-preview を取得していない"
    # プレビュー取得が確認ダイアログ表示より前に来る。
    assert js.index("delete-preview") < js.index("の削除")
    # 確認ダイアログ本体の前にプレビュー取得がある（成功ダイアログ
    # ではなく確認側で使う）。
    assert js.index("delete-preview") < js.index("showDialog({")
    # タイトルは「買い注文の削除」「売り注文の削除」。
    assert "買い注文" in js and "売り注文" in js and "の削除" in js


def test_history_delete_dialog_body_shows_impact(client, db):
    _seed_history_rows_with_broker(client, db)
    js = _delete_handler(client.get("/orders-and-stock-events").text)
    # 変わる場合の本文の形:
    # 「保有は ○株（平均取得単価 ○円）→ ○株（○円）に変わります」
    assert "保有は " in js
    assert "株（平均取得単価 " in js
    assert "円）→ " in js
    assert "円）に変わります" in js
    # プレビューの前後値から本文を組み立てる。
    assert "shares_before" in js and "shares_after" in js
    assert "avg_before" in js and "avg_after" in js
    # 変わらない場合の本文（句点あり）。
    assert "現在の保有への影響はありません。" in js


def test_history_delete_dialog_body_shows_target(client, db):
    _seed_history_rows_with_broker(client, db)
    page = client.get("/orders-and-stock-events").text
    js = _delete_handler(page)
    # 対象（銘柄名・コード・口座区分・証券会社）を本文に入れるため、
    # ハンドラがボタンの dataset から対象情報を読む。
    assert "dataset.code" in js
    assert "dataset.name" in js
    assert "dataset.broker" in js
    assert ("dataset.accountType" in js
            or "dataset.account_type" in js)
    # 削除ボタンが対象情報を data 属性で運ぶ（買い・売り両方）。
    tags = _delete_button_tags(page)
    assert len(tags) >= 2, tags
    for tag in tags:
        assert 'data-code="9999"' in tag, tag
        assert 'data-name="テスト銘柄"' in tag, tag
        assert 'data-account-type="特定"' in tag, tag
        assert f'data-broker="{BROKER}"' in tag, tag


def test_history_delete_still_deletes_after_confirm(client, db):
    # 回帰ガード寄り: プレビュー配線後も実際の削除（DELETE）と
    # 成功ダイアログはハンドラに残る。
    _seed_history_rows_with_broker(client, db)
    js = _delete_handler(client.get("/orders-and-stock-events").text)
    assert "apiJson('DELETE'" in js or 'apiJson("DELETE"' in js
    assert "を削除しました。" in js


# ------------------------------------------- 株式イベント削除ダイアログ


def _seed_ratio_event(client, db):
    seed_settings(db)
    _seed_stock(db)
    _seed_holding_row(db, shares=100, avg_price=900)
    r = client.post("/api/v1/stock-events", json={
        "kind": "ratio", "code": "9999", "account_type": "特定",
        "event_date": d(-5).isoformat(), "ratio_from": 1, "ratio_to": 3,
    })
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_stock_event_delete_no_effect_message_has_period(client, db):
    _seed_ratio_event(client, db)
    js = _stock_event_delete_js(client.get("/orders-and-stock-events").text)
    # 全キーが同値の場合の文言は句点ありで統一する。
    assert "現在の保有への影響はありません。" in js


def test_stock_event_delete_shows_only_changed_keys(client, db):
    _seed_ratio_event(client, db)
    page = client.get("/orders-and-stock-events").text
    # 削除ボタンのクリックハンドラの範囲だけを見る（ページ末尾の
    # 無関係なスクリプトを拾わないため、キャンセルボタンの配線まで）。
    start = page.index("[data-stock-event-del]")
    end = page.index("stock-event-delete-cancel", start)
    js = page[start:end]
    # 変わるキーだけに絞る: 前後の比較で keys を filter する。
    assert ".filter(" in js
    assert "shares_before" in js and "shares_after" in js
    assert "avg_before" in js and "avg_after" in js


def test_stock_event_delete_result_dialog_shows_target(client, db):
    event_id = _seed_ratio_event(client, db)
    page = client.get("/orders-and-stock-events").text
    js = _stock_event_delete_js(page)
    # 結果ダイアログに対象（種別・銘柄）が含まれる: 削除ボタンが
    # 種別と銘柄を data 属性で運び、結果ダイアログがそれを使う。
    tags = re.findall(r"<button[^>]*data-stock-event-del[^>]*>", page)
    assert tags, "株式イベントの削除ボタンがありません"
    tag = next(t for t in tags
               if f'data-stock-event-del="{event_id}"' in t)
    assert ("9999" in tag or "テスト銘柄" in tag), tag
    assert ("分割・併合" in tag or "ratio" in tag), tag
    apply_at = js.index("stock-event-delete-apply")
    result_js = js[apply_at:]
    assert "削除しました" in result_js
    assert "dataset" in result_js or "dataset" in js
    assert ("9999" in result_js or "テスト銘柄" in result_js
            or "dataset" in result_js), result_js
