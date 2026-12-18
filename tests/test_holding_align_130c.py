"""Issue #130 分割PR 130c: 「実績に合わせる」と保有追加の基点化、
保有削除の撤去（仕様書 §3.4・§3.2）。

独立した保有の編集機能は作らない。現在の導出値と実態のずれは、
保有の行からの「実績に合わせる」（今日の基点を置く）で直す。
絶対値の指定（手動追加）も基点イベントとして表す。保有を0にする
操作は「実績に合わせる（0株）」であり、独立した保有削除は廃止する。

契約:
1. 実績に合わせる: POST /api/v1/holdings/{id}/align、
   ボディ {"shares": int, "avg_price": float|null}、応答 204。
   対象キーは holdings 行の (code, account_type, broker)。
   そのキーに旧方式のイベント列が残っていれば先に新モデルへ
   変換し、今日 (JST) の日付で基点イベント
   (abs_shares=shares、abs_avg_price=avg_price) を追加して
   再導出する。shares=0 のとき abs_avg_price は NULL で、
   導出結果は0株 (保有行なし) になる。
   バリデーション (422): shares が負、avg_price が負、
   shares>0 で avg_price が未指定。存在しない id は 404。
2. 保有の追加 (POST /api/v1/holdings、API 形状は維持) は、
   旧方式の 'add' イベント＋holdings 直接書き込みではなく、
   対象キーの旧イベント列を変換したうえで今日の基点イベント
   (入力された株数・平均取得単価の絶対値) で記録する。
   既に同じキーの保有がある場合も基点で絶対値に置き換わる
   (合算しない、409 にならない)。
3. 保有削除の撤去: 一覧の行の「削除」ボタン、
   DELETE /api/v1/holdings/{id}、対応するサービス処理を撤去。
   削除後はエンドポイントが存在しない (404)。
4. 画面 (保有株一覧): 各行に「実績に合わせる」ボタン (行内
   ボタン)。ダイアログで株数と平均取得単価を入力 (初期値は
   現在の導出値)。失敗メッセージは
   「実績に合わせられませんでした」。

旧方式の状態の作り方は test_trade_delete_unify_130a.py と同じ
流儀 (event_date を持たない連動イベントを直接積む)。

Red の確認 (想定): 現行実装に align エンドポイントが無く
(404)、保有追加は 'add' イベント＋409、保有削除が現役のため、
ガード (404 を期待する削除撤去の一部・バリデーションの一部)
を除き失敗する。
"""
import datetime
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
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s) ON CONFLICT DO NOTHING",
        (name,),
    )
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


def _baselines(db, code="9999"):
    return [e for e in _events(db, code) if e["kind"] == "baseline"]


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


def _seed_holding_row(db, shares=100, avg_price=800, broker=None,
                      code="9999", account_type="特定"):
    """イベントを持たない保有行だけを置く (旧データの初期状態)。"""
    _seed_stock(db, code)
    _set_holding(db, shares, avg_price, code, account_type, broker)
    db.commit()
    return _holding(db, code, account_type, broker)


def _after_buy(before, delta, price):
    shares, avg = before
    new_shares = shares + delta
    if new_shares == 0:
        return (0, None)
    total = Decimal(shares) * avg if avg is not None else Decimal(0)
    total += Decimal(delta) * Decimal(str(price))
    return (new_shares, total / Decimal(new_shares))


def _record_legacy_event(db, *, kind, source_type, source_id, delta,
                         before, after, broker=None, code="9999",
                         account_type="特定"):
    """event_date を持たない (旧方式) イベントを1件積む。"""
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


def _legacy_buy(db, *, executed=100, avg_price=1000, broker=None,
                code="9999", account_type="特定"):
    """旧方式イベントだけを持つ買いを直接積み、保有も連動させる。"""
    _seed_stock(db, code)
    before = _state(db, code, account_type, broker)
    after = _after_buy(before, executed, avg_price)
    lot = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, broker, executed_shares)"
        " VALUES (%s, 'テスト銘柄', %s, %s, %s, %s, %s, %s) RETURNING *",
        (code, avg_price, executed,
         "約定済" if executed else "注文中", account_type, broker,
         executed),
    ).fetchone()
    _set_holding(db, after[0], after[1], code, account_type, broker)
    _record_legacy_event(
        db, kind="buy", source_type="buy_lot", source_id=lot["id"],
        delta=executed, before=before, after=after, broker=broker,
        code=code, account_type=account_type)
    db.commit()
    return lot["id"]


def _legacy_sale(db, *, executed=30, buy_price=800, sell_price=1200,
                 broker=None, code="9999", account_type="特定"):
    """旧方式イベントだけを持つ売りを直接積み、保有も連動させる。"""
    _seed_stock(db, code)
    before = _state(db, code, account_type, broker)
    remaining = before[0] - executed
    after = (remaining, before[1]) if remaining else (0, None)
    sale = db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price,"
        " sell_shares, executed_shares, profit, status, account_type,"
        " broker) VALUES (%s, 'テスト銘柄', %s, %s, %s, %s, %s, %s,"
        " %s, %s) RETURNING *",
        (code, buy_price, sell_price, executed, executed,
         (sell_price - buy_price) * executed, "自動", account_type,
         broker),
    ).fetchone()
    _set_holding(db, after[0], after[1], code, account_type, broker)
    _record_legacy_event(
        db, kind="sell", source_type="sale", source_id=sale["id"],
        delta=-executed, before=before, after=after, broker=broker,
        code=code, account_type=account_type)
    db.commit()
    return sale["id"]


def _buy_api(client, **over):
    """新モデルの買い (約定済) を API で登録する。"""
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


# ------------------------------------------------------- 実績に合わせる


def test_align_changes_shares_and_avg_with_baseline_today(client, db):
    holding = _seed_holding_row(db, shares=100, avg_price=800)
    r = _align(client, holding["id"], shares=150, avg_price=900)
    assert r.status_code == 204, r.text
    _assert_holding(db, 150, 900)

    baselines = _baselines(db)
    assert len(baselines) == 1
    base = baselines[0]
    assert base["event_date"] == TODAY
    assert base["abs_shares"] == 150
    assert float(base["abs_avg_price"]) == pytest.approx(900.0)
    assert base["account_type"] == "特定"


def test_align_reduces_shares_on_new_model_key(client, db):
    _seed_stock(db)
    _buy_api(client)  # 100 @ 1000, 約定日 d(-10)
    holding = _holding(db)
    r = _align(client, holding["id"], shares=40, avg_price=1000)
    assert r.status_code == 204, r.text
    _assert_holding(db, 40, 1000)


def test_align_overrides_earlier_deltas(client, db):
    # 基点より前の差分は、今日の基点に覆われて効かなくなる。
    _seed_stock(db)
    _buy_api(client)  # +100 @ 1000 (d(-10))
    _buy_api(client, avg_price=1200, shares=50, executed_shares=50,
             executed_date=d(-5).isoformat())  # -> 150 @ 1066.67
    _assert_holding(db, 150, pytest.approx(1066.67, abs=0.01))
    holding = _holding(db)
    r = _align(client, holding["id"], shares=120, avg_price=950)
    assert r.status_code == 204, r.text
    _assert_holding(db, 120, 950)


def test_align_to_zero_removes_holding_and_nulls_avg(client, db):
    holding = _seed_holding_row(db, shares=100, avg_price=800)
    r = _align(client, holding["id"], shares=0, avg_price=None)
    assert r.status_code == 204, r.text
    _assert_holding(db, 0)
    baselines = _baselines(db)
    assert len(baselines) == 1
    assert baselines[0]["event_date"] == TODAY
    assert baselines[0]["abs_shares"] == 0
    # 0株では平均取得単価は意味を持たないので NULL。
    assert baselines[0]["abs_avg_price"] is None


def test_align_to_zero_with_avg_price_given_stores_null(client, db):
    holding = _seed_holding_row(db, shares=100, avg_price=800)
    r = _align(client, holding["id"], shares=0, avg_price=500)
    assert r.status_code == 204, r.text
    _assert_holding(db, 0)
    baselines = _baselines(db)
    assert len(baselines) == 1
    assert baselines[0]["abs_avg_price"] is None


def test_align_twice_same_day_latest_wins(client, db):
    holding = _seed_holding_row(db, shares=100, avg_price=800)
    assert _align(client, holding["id"], shares=150,
                  avg_price=900).status_code == 204
    _assert_holding(db, 150, 900)
    # 保有行は同じキーのまま (id は導出キャッシュの行を引き継ぐ)。
    holding = _holding(db)
    assert _align(client, holding["id"], shares=80,
                  avg_price=700).status_code == 204
    _assert_holding(db, 80, 700)
    todays = [b for b in _baselines(db) if b["event_date"] == TODAY]
    assert len(todays) == 2


def test_align_legacy_buy_key_converts_first(client, db):
    lot_id = _legacy_buy(db, executed=100, avg_price=1000)
    _assert_holding(db, 100, 1000)
    holding = _holding(db)
    r = _align(client, holding["id"], shares=60, avg_price=1100)
    assert r.status_code == 204, r.text
    _assert_holding(db, 60, 1100)
    # 旧方式の買いイベントは変換されて日付を持つ差分になっている。
    buy_events = [e for e in _events(db)
                  if e["source_type"] == "buy_lot"
                  and e["source_id"] == lot_id
                  and e["delta_shares"] is not None]
    assert buy_events
    assert all(e["event_date"] is not None for e in buy_events)
    baselines = [b for b in _baselines(db) if b["event_date"] == TODAY]
    assert len(baselines) == 1
    assert baselines[0]["abs_shares"] == 60
    assert float(baselines[0]["abs_avg_price"]) == pytest.approx(1100.0)


def test_align_legacy_sale_key_converts_first(client, db):
    _seed_holding_row(db, shares=100, avg_price=800)
    _legacy_sale(db, executed=30)  # -> 70 @ 800
    _assert_holding(db, 70, 800)
    holding = _holding(db)
    r = _align(client, holding["id"], shares=50, avg_price=800)
    assert r.status_code == 204, r.text
    _assert_holding(db, 50, 800)
    sell_events = [e for e in _events(db) if e["kind"] == "sell"]
    assert sell_events
    assert all(e["event_date"] is not None for e in sell_events)


def test_align_then_delete_old_trade_keeps_aligned_state(client, db):
    # 実績に合わせた後に旧取引を削除しても、合わせた基点は
    # 調整されず保有は変わらない (変換経由で差分イベント化
    # されているため、削除は通常の void として扱われる)。
    lot_id = _legacy_buy(db, executed=100, avg_price=1000)
    holding = _holding(db)
    assert _align(client, holding["id"], shares=60,
                  avg_price=1100).status_code == 204
    r = client.delete(f"/api/v1/buys/{lot_id}")
    assert r.status_code == 204, r.text
    _assert_holding(db, 60, 1100)
    # 基点そのものは訂正 (baseline_correction) で調整されない。
    assert [e for e in _events(db)
            if e["kind"] == "baseline_correction"] == []
    todays = [b for b in _baselines(db) if b["event_date"] == TODAY]
    assert len(todays) == 1
    assert todays[0]["abs_shares"] == 60
    assert float(todays[0]["abs_avg_price"]) == pytest.approx(1100.0)


def test_align_delta_dated_before_baseline_is_absorbed(client, db):
    # 基点より前の日付の取引は、基点に含まれているものとして
    # 登録しても現在の保有には効かない (§1.2・§3.5 の選択フロー)。
    holding = _seed_holding_row(db, shares=100, avg_price=800)
    assert _align(client, holding["id"], shares=120,
                  avg_price=950).status_code == 204
    _buy_api(client, avg_price=500, shares=50, executed_shares=50,
             executed_date=d(-3).isoformat(), baseline_included=True)
    _assert_holding(db, 120, 950)


def test_align_scoped_to_broker_key(client, db):
    _seed_broker(db)
    broker_row = _seed_holding_row(db, shares=100, avg_price=800,
                                   broker=BROKER)
    _seed_holding_row(db, shares=50, avg_price=500, broker=None)
    r = _align(client, broker_row["id"], shares=30, avg_price=600)
    assert r.status_code == 204, r.text
    _assert_holding(db, 30, 600, broker=BROKER)
    # 同じ銘柄・口座区分でも証券会社が違うキーは変わらない。
    _assert_holding(db, 50, 500, broker=None)
    baselines = [b for b in _baselines(db) if b["event_date"] == TODAY]
    assert len(baselines) == 1
    assert baselines[0]["broker"] == BROKER


def test_align_openapi_path_exists(client, db):
    doc = client.get("/openapi.json").json()
    assert "post" in doc["paths"]["/api/v1/holdings/{id}/align"]


# ------------------------------------------- 実績に合わせる: バリデーション


def test_align_unknown_id_is_404(client, db):
    r = _align(client, 999999)
    assert r.status_code == 404


def test_align_negative_shares_is_422(client, db):
    holding = _seed_holding_row(db)
    r = _align(client, holding["id"], shares=-1, avg_price=900)
    assert r.status_code == 422
    _assert_holding(db, 100, 800)
    assert _baselines(db) == []


def test_align_negative_avg_price_is_422(client, db):
    holding = _seed_holding_row(db)
    r = _align(client, holding["id"], shares=10, avg_price=-1)
    assert r.status_code == 422
    _assert_holding(db, 100, 800)
    assert _baselines(db) == []


def test_align_positive_shares_without_avg_price_is_422(client, db):
    holding = _seed_holding_row(db)
    r = _align(client, holding["id"], shares=10, avg_price=None)
    assert r.status_code == 422
    _assert_holding(db, 100, 800)
    assert _baselines(db) == []


def test_align_missing_shares_is_422(client, db):
    holding = _seed_holding_row(db)
    r = client.post(f"/api/v1/holdings/{holding['id']}/align",
                    json={"avg_price": 900})
    assert r.status_code == 422
    _assert_holding(db, 100, 800)


# ------------------------------------------------------- 保有追加の基点化


def test_add_holding_records_baseline_event_today(client, db):
    _seed_stock(db)
    r = _add_holding(client, db)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["code"] == "9999"
    assert body["shares"] == 100
    assert float(body["avg_price"]) == pytest.approx(800.0)
    _assert_holding(db, 100, 800, broker=BROKER)

    events = _events(db)
    # 旧方式の 'add' イベントではなく、今日の基点で記録される。
    assert [e for e in events if e["kind"] == "add"] == []
    baselines = _baselines(db)
    assert len(baselines) == 1
    base = baselines[0]
    assert base["event_date"] == TODAY
    assert base["abs_shares"] == 100
    assert float(base["abs_avg_price"]) == pytest.approx(800.0)


def test_add_holding_existing_key_replaces_absolute(client, db):
    # 既に同じキーの保有があっても 409 にならず、基点で
    # 絶対値に置き換わる (合算しない)。
    _seed_broker(db)
    _seed_holding_row(db, shares=100, avg_price=800, broker=BROKER)
    r = _add_holding(client, db, shares=30, avg_price=600)
    assert r.status_code == 201, r.text
    rows = db.execute(
        "SELECT * FROM holdings WHERE code = '9999'").fetchall()
    assert len(rows) == 1
    _assert_holding(db, 30, 600, broker=BROKER)
    baselines = [b for b in _baselines(db) if b["event_date"] == TODAY]
    assert len(baselines) == 1
    assert baselines[0]["abs_shares"] == 30
    assert float(baselines[0]["abs_avg_price"]) == pytest.approx(600.0)


def test_add_holding_replaces_new_model_key(client, db):
    _seed_stock(db)
    _seed_broker(db)
    _buy_api(client, broker=BROKER)  # 100 @ 1000
    r = _add_holding(client, db, shares=25, avg_price=400)
    assert r.status_code == 201, r.text
    _assert_holding(db, 25, 400, broker=BROKER)


def test_add_holding_legacy_key_converts_first(client, db):
    _seed_broker(db)
    lot_id = _legacy_buy(db, executed=100, avg_price=1000,
                         broker=BROKER)
    _assert_holding(db, 100, 1000, broker=BROKER)
    r = _add_holding(client, db, shares=10, avg_price=300)
    assert r.status_code == 201, r.text
    _assert_holding(db, 10, 300, broker=BROKER)
    buy_events = [e for e in _events(db)
                  if e["source_type"] == "buy_lot"
                  and e["source_id"] == lot_id
                  and e["delta_shares"] is not None]
    assert buy_events
    assert all(e["event_date"] is not None for e in buy_events)
    baselines = [b for b in _baselines(db) if b["event_date"] == TODAY]
    assert len(baselines) == 1
    assert baselines[0]["abs_shares"] == 10


def test_add_holding_other_account_stays_separate(client, db):
    # 同一証券会社で口座だけが違う分離の検証にする。
    _seed_holding_row(db, shares=100, avg_price=800, broker=BROKER)
    r = _add_holding(client, db, account_type="NISA", shares=20,
                     avg_price=900)
    assert r.status_code == 201, r.text
    _assert_holding(db, 100, 800, broker=BROKER, account_type="特定")
    _assert_holding(db, 20, 900, broker=BROKER, account_type="NISA")
    baselines = [b for b in _baselines(db) if b["event_date"] == TODAY]
    assert len(baselines) == 1
    assert baselines[0]["account_type"] == "NISA"
    assert baselines[0]["broker"] == BROKER


# --------------------------------------------------------- 保有削除の撤去


def test_delete_holding_endpoint_is_404_and_row_stays(client, db):
    holding = _seed_holding_row(db)
    r = client.delete(f"/api/v1/holdings/{holding['id']}")
    assert r.status_code == 404
    _assert_holding(db, 100, 800)


def test_delete_holding_unknown_id_is_404(client, db):
    r = client.delete("/api/v1/holdings/999999")
    assert r.status_code == 404


def test_openapi_has_no_holding_delete(client, db):
    doc = client.get("/openapi.json").json()
    assert "delete" not in doc["paths"].get("/api/v1/holdings/{id}", {})


# ------------------------------------------------------------------ 画面


def test_dashboard_row_has_no_align_button_and_no_delete_button(
        client, db):
    # 2026-12-08 決定: 実績に合わせる入口は銘柄詳細画面へ集約され、
    # 保有銘柄一覧の行には操作ボタンを置かない。
    _seed_holding_row(db)
    page = client.get("/").text
    assert "data-holding-align" not in page
    assert "data-holding-delete" not in page


