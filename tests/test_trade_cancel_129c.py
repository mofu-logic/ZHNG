"""Issue #129 分割PR 129c: 注文の取消し（仕様書 §3.7）。

取消エンドポイント（POST /api/v1/buys/{id}/cancel と
POST /api/v1/sales/{id}/cancel。振る舞いはサービス層が担う）の
契約と、売買履歴画面（/orders-and-stock-events）の表示を固定する:

1. 完全約定した注文（約定株数の合計が注文株数以上）の取消は
   できない（API は 409、cancelled_at は立たず保有も変わらない）。
   判定は保存された状態ではなく約定合計から導出した状態で行う
   （保存状態が「注文中」でも約定合計が注文株数に達していれば
   取消不可、保存状態が「約定済」でも約定合計が一部なら取消可）。
   対象は新モデル・旧モデルを問わない。executed_shares が NULL の
   旧データ行は、保存状態が「約定済」なら完全約定として取消
   できない（保存状態が完全約定でない NULL 行は従来どおり取消可）。
2. 一部約定のまま取り消した場合、約定済みの分はそのまま残る
   （新モデル分は 129a の「記録のみ」を維持し、保有が変わらない）。
3. 取り消した注文は履歴から削除できる（新モデル分は 129a で
   実装済み。ここでは回帰のガードとして固定する）。
4. 表示: 売買履歴の表で、一部約定のまま取り消された注文は、
   状態の表示に取消済みであることが併記される（状態表示に
   「取消」という語が含まれることまでを固定する。細部の文言・
   タグの形は実装側が DESIGN.md 第12節と §3.7 の書き分けに
   合わせて決める）。
5. 取消の確認ダイアログに「元に戻ります」という表現が含まれず、
   未約定分の打切りであることが伝わる文言になっている。
6. 完全約定でない注文の取消は従来どおり成功する（注文中・
   一部約定、買い・売り）。再取消は従来どおり 409。

Red の確認（想定）: 現行の取消には完全約定の判定が無いため
1 のテストは 200 が返って失敗し、4 は状態表示に「取消」が
無いため、5 は旧文言「保有への反映も元に戻ります」が残るため
失敗する。2・3・6 は実装済みの振る舞いのガードとして合格する。
"""
import datetime
import re

from app.config import JST

TODAY = datetime.datetime.now(JST).date()


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


def _seed_stock(db, code="9999"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト銘柄', '東証') ON CONFLICT(code) DO NOTHING",
        (code,),
    )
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


def _buy_row(db, lot_id):
    return db.execute(
        "SELECT * FROM buy_lots WHERE id = %s", (lot_id,)
    ).fetchone()


def _sale_row(db, sale_id):
    return db.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()


def _insert_buy(db, *, code="9999", shares=100, executed_shares=100,
                status="約定済", account_type=None):
    """取引行を直接積む（保存状態と約定株数を独立に選ぶため）。"""
    _seed_stock(db, code)
    row = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, executed_shares, executed_date)"
        " VALUES (%s, 'テスト銘柄', 1000, %s, %s, %s, %s, %s) RETURNING *",
        (code, shares, status, account_type, executed_shares, d(-10)),
    ).fetchone()
    db.commit()
    return row["id"]


def _insert_sale(db, *, code="9999", sell_shares=100, executed_shares=100,
                 status="約定済", account_type=None):
    _seed_stock(db, code)
    row = db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price, sell_shares,"
        " executed_shares, executed_date, status, account_type)"
        " VALUES (%s, 'テスト銘柄', 800, 1200, %s, %s, %s, %s, %s)"
        " RETURNING *",
        (code, sell_shares, executed_shares, d(-5), status, account_type),
    ).fetchone()
    db.commit()
    return row["id"]


# ------------------------------------------- 1. 完全約定は取消できない


def test_cancel_fully_executed_buy_is_409_and_changes_nothing(client, db):
    _seed_stock(db)
    buy_id = _buy(client)  # 100/100 約定済（新モデル）
    assert _holding(db)["shares"] == 100

    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 409, r.text
    assert _buy_row(db, buy_id)["cancelled_at"] is None
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 1000.0


def test_cancel_fully_executed_sale_is_409_and_changes_nothing(client, db):
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    sale_id = _sale(client, executed_shares=100)  # 100/100 約定済
    assert _holding(db) is None  # 全株売却済み

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 409, r.text
    assert _sale_row(db, sale_id)["cancelled_at"] is None
    assert _holding(db) is None


def test_cancel_buy_filled_through_execution_additions_is_409(client, db):
    # 129b の約定追加で約定合計が注文株数に達した注文も完全約定。
    _seed_stock(db)
    buy_id = _buy(client, executed_shares=0, executed_date=None,
                  status="注文中")
    r = client.post(
        f"/api/v1/buys/{buy_id}/executions",
        json={"executed_date": d(-5).isoformat(),
              "executed_shares": 100, "price": 1100})
    assert r.status_code == 200, r.text

    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 409, r.text
    assert _buy_row(db, buy_id)["cancelled_at"] is None


def test_cancel_buy_derived_from_executed_total_not_stored_status(
        client, db):
    # 保存状態は「注文中」でも、約定合計が注文株数に達していれば
    # 完全約定として取消できない（判定は導出で行う）。
    buy_id = _insert_buy(db, status="注文中", executed_shares=100)
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 409, r.text
    assert _buy_row(db, buy_id)["cancelled_at"] is None


def test_cancel_sale_derived_from_executed_total_not_stored_status(
        client, db):
    sale_id = _insert_sale(db, status="注文中", executed_shares=100)
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 409, r.text
    assert _sale_row(db, sale_id)["cancelled_at"] is None


def test_cancel_over_executed_buy_is_409(client, db):
    # 約定合計が注文株数を超える行（「以上」）も完全約定扱い。
    buy_id = _insert_buy(db, status="約定済", executed_shares=120)
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 409, r.text
    assert _buy_row(db, buy_id)["cancelled_at"] is None


def test_cancel_stored_filled_but_partially_executed_buy_succeeds(
        client, db):
    # 保存状態が「約定済」でも約定合計が一部なら、導出が優先され
    # 取消できる。
    buy_id = _insert_buy(db, status="約定済", executed_shares=30)
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200, r.text
    assert _buy_row(db, buy_id)["cancelled_at"] is not None


def test_cancel_stored_filled_but_partially_executed_sale_succeeds(
        client, db):
    sale_id = _insert_sale(db, status="約定済", executed_shares=30)
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    assert _sale_row(db, sale_id)["cancelled_at"] is not None


def test_cancel_legacy_null_executed_filled_buy_is_409(client, db):
    # executed_shares が NULL の旧データ行は、保存状態が「約定済」
    # なら完全約定として取消できない。
    buy_id = _insert_buy(db, status="約定済", executed_shares=None)
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 409, r.text
    assert _buy_row(db, buy_id)["cancelled_at"] is None


def test_cancel_legacy_null_executed_filled_sale_is_409(client, db):
    sale_id = _insert_sale(db, status="約定済", executed_shares=None)
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 409, r.text
    assert _sale_row(db, sale_id)["cancelled_at"] is None


def test_cancel_legacy_null_executed_open_buy_succeeds(client, db):
    # NULL 行でも保存状態が完全約定でなければ従来どおり取消できる。
    buy_id = _insert_buy(db, status="注文中", executed_shares=None)
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200, r.text
    assert _buy_row(db, buy_id)["cancelled_at"] is not None


def test_cancel_legacy_null_executed_partial_sale_succeeds(client, db):
    sale_id = _insert_sale(db, status="一部約定", executed_shares=None)
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    assert _sale_row(db, sale_id)["cancelled_at"] is not None


# --------------------------------- 2. 一部約定の取消: 約定分は残る（ガード）


def test_cancel_partial_buy_keeps_executed_shares_in_holding(client, db):
    _seed_stock(db)
    buy_id = _buy(client, executed_shares=30, status="一部約定")
    assert _holding(db)["shares"] == 30

    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    holding = _holding(db)
    assert holding["shares"] == 30
    assert float(holding["avg_price"]) == 1000.0
    events = _events(db)
    assert len(events) == 1
    assert events[0]["voided_at"] is None


def test_cancel_partial_sale_keeps_executed_shares_sold(client, db):
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    sale_id = _sale(client)  # 約定30 -> 70株
    assert _holding(db)["shares"] == 70

    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None
    holding = _holding(db)
    assert holding["shares"] == 70
    assert float(holding["avg_price"]) == 800.0
    assert all(ev["voided_at"] is None for ev in _events(db))


# --------------------------------- 3. 取消後の削除ができる（ガード）


def test_delete_cancelled_partial_buy_removes_it_and_its_effect(
        client, db):
    _seed_stock(db)
    buy_id = _buy(client, executed_shares=30, status="一部約定")
    assert client.post(
        f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    assert _holding(db)["shares"] == 30

    r = client.delete(f"/api/v1/buys/{buy_id}")
    assert r.status_code == 204, r.text
    assert _buy_row(db, buy_id) is None
    assert _holding(db) is None
    events = _events(db)
    assert len(events) == 1
    assert events[0]["voided_at"] is not None


def test_delete_cancelled_partial_sale_removes_it_and_its_effect(
        client, db):
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    sale_id = _sale(client)  # 約定30 -> 70株
    assert client.post(
        f"/api/v1/sales/{sale_id}/cancel").status_code == 200
    assert _holding(db)["shares"] == 70

    r = client.delete(f"/api/v1/sales/{sale_id}")
    assert r.status_code == 204, r.text
    assert _sale_row(db, sale_id) is None
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 800.0


# --------------------------------- 6. 完全約定でない取消の成功と再取消


def test_cancel_open_buy_succeeds(client, db):
    _seed_stock(db)
    buy_id = _buy(client, executed_shares=0, executed_date=None,
                  status="注文中")
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None


def test_cancel_open_sale_succeeds(client, db):
    _seed_stock(db)
    sale_id = _sale(client, executed_shares=0, executed_date=None)
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["cancelled_at"] is not None


def test_recancel_buy_is_409(client, db):
    _seed_stock(db)
    buy_id = _buy(client, executed_shares=30, status="一部約定")
    assert client.post(
        f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    r = client.post(f"/api/v1/buys/{buy_id}/cancel")
    assert r.status_code == 409, r.text


def test_recancel_sale_is_409(client, db):
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    sale_id = _sale(client)
    assert client.post(
        f"/api/v1/sales/{sale_id}/cancel").status_code == 200
    r = client.post(f"/api/v1/sales/{sale_id}/cancel")
    assert r.status_code == 409, r.text


# ------------------------------------------------------- 4. 表示


def _rows(html):
    return re.findall(r"<tr>.*?</tr>", html, re.S)


def _row_for(html, code):
    for row in _rows(html):
        if code in row:
            return row
    raise AssertionError(f"row for {code} not found")


def _status_text(row):
    """行の状態表示（tag 群）のテキスト。"""
    tags = re.findall(r'<span class="tag[^"]*">(.*?)</span>', row, re.S)
    return "".join(tags)


def test_history_marks_cancelled_partial_buy_in_status(client, db):
    _seed_stock(db, "9501")
    buy_id = _buy(client, code="9501", executed_shares=30,
                  status="一部約定")
    assert client.post(
        f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    html = client.get("/orders-and-stock-events").text.split('id="sales"', 1)[0]
    status = _status_text(_row_for(html, "9501"))
    assert "一部約定" in status
    assert "取消" in status


def test_history_marks_cancelled_partial_sale_in_status(client, db):
    _seed_stock(db, "9502")
    _seed_holding(db, code="9502", shares=100, avg_price=800)
    sale_id = _sale(client, code="9502")  # 一部約定30
    assert client.post(
        f"/api/v1/sales/{sale_id}/cancel").status_code == 200
    html = client.get("/orders-and-stock-events").text.split('id="sales"', 1)[1]
    status = _status_text(_row_for(html, "9502"))
    assert "一部約定" in status
    assert "取消" in status


def test_history_does_not_mark_uncancelled_partial_buy_as_cancelled(
        client, db):
    _seed_stock(db, "9503")
    _buy(client, code="9503", executed_shares=30, status="一部約定")
    html = client.get("/orders-and-stock-events").text.split('id="sales"', 1)[0]
    status = _status_text(_row_for(html, "9503"))
    assert "一部約定" in status
    assert "取消" not in status


# --------------------------------------- 5. 取消ダイアログの文言是正


def test_cancel_dialog_does_not_say_effects_are_rolled_back(client, db):
    _seed_stock(db)
    _buy(client, executed_shares=30, status="一部約定")
    html = client.get("/orders-and-stock-events").text
    assert "元に戻ります" not in html


def test_cancel_dialog_says_unexecuted_remainder_is_cut_off(client, db):
    _seed_stock(db)
    _buy(client, executed_shares=30, status="一部約定")
    html = client.get("/orders-and-stock-events").text
    # 取消の確認ダイアログの文言に、未約定分の打切りであることが
    # 伝わる表現（「未約定」を含む）があること。
    assert "未約定" in html
