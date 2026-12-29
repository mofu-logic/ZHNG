"""Issue #133 分割PR 133c: その他の取得（相続・贈与による取得）。

仕様（133c の分割仕様）が定める契約を、実装に先立って失敗するテストで
固定する。対象は POST /api/v1/stock-events の kind="other_acquisition"、
サービス層 list_stock_events、取引履歴画面（GET /orders-and-stock-events）の株式
イベントタブと追加ダイアログ、削除プレビュー／削除（133a の土台）:

1. API の kind は "other_acquisition"。入力は code / account_type
   （許可リストのみ）/ broker（任意・登録済みのみ）/ shares（取得
   株数、正の整数）/ price（引き継いだ単価、必須、0以上）/
   event_date（名義変更が完了した日）。
2. 記録は買いではない取得の差分として、kind='other_acquisition'、
   delta_shares=+shares、price=引き継いだ単価の単一イベント
   （対ではない。event_group_id は持たない）。導出では引き継いだ
   単価で平均取得単価に混ざる（加重平均）。
3. キーに新モデルイベントが無く保有行だけがある場合は開始基点を
   置いてから記録する。保有が無いキーでは新規の保有として導出
   される。イベントには処理順での shares_before / shares_after /
   avg_price_before / avg_price_after を記録する。
4. 検証: shares が0以下・非整数なら 422。price が欠落・負数なら
   422。許可リスト外の account_type、未登録の broker は 422。
5. 一覧: list_stock_events に1行で現れ、GET /orders-and-stock-events の株式
   イベントタブでは種別「その他の取得」と表示され、内容に株数と
   単価が含まれる。
6. 削除: イベント id でプレビュー／削除でき、void してキーが
   再構築され取得前の状態に戻る。
7. 追加ダイアログ（orders.html）: 種別セレクトに「その他の取得」
   が加わり、その項目群（銘柄コード・口座・証券会社・株数・
   引き継いだ単価・日付）が表示される。

Red の確認（想定）: 現行実装の POST /api/v1/stock-events は
kind="ratio" 以外を 422 で弾くため、登録・一覧・削除の各テストは
そのアサーションで失敗する想定。また orders.html の内容欄は
other_acquisition の株数・単価を表示せず、追加ダイアログにも
種別「その他の取得」と引き継いだ単価の入力が無いため、画面の
テストも失敗する想定。
"""
import datetime
from decimal import Decimal

import pytest

from conftest import seed_settings

from app import services
from app.config import JST

TODAY = datetime.datetime.now(JST).date()
BROKER = "テスト証券"


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


# ------------------------------------------------------------------ 種まき


def _seed_stock(db, code="9999", name="テスト銘柄"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, %s, '東証') ON CONFLICT(code) DO NOTHING",
        (code, name),
    )
    db.commit()


def _seed_broker(db, name=BROKER):
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s) ON CONFLICT DO NOTHING",
        (name,),
    )
    db.commit()


def _seed_holding(db, code="9999", account_type="特定", broker=None,
                  avg_price=900, shares=100):
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price, shares)"
        " VALUES (%s, %s, %s, %s, %s)",
        (code, account_type, broker, avg_price, shares),
    )
    db.commit()


# ------------------------------------------------------------------ 参照


def _holding(db, code="9999", account_type="特定", broker=None):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _assert_holding(db, shares, avg_price, **key):
    holding = _holding(db, **key)
    assert holding is not None, f"保有行がありません: {key}"
    assert holding["shares"] == shares
    assert float(holding["avg_price"]) == pytest.approx(avg_price)


def _events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id", (code,)
    ).fetchall()


def _acquisition_events(db, code="9999"):
    return [e for e in _events(db, code)
            if e["kind"] == "other_acquisition"]


def _acquisition_event(db, code="9999"):
    rows = _acquisition_events(db, code)
    assert len(rows) == 1, f"その他の取得イベントが1件ではありません: {rows!r}"
    return rows[0]


def _numbers(value):
    found = []
    if isinstance(value, dict):
        for v in value.values():
            found.extend(_numbers(v))
    elif isinstance(value, (list, tuple)):
        for v in value:
            found.extend(_numbers(v))
    elif isinstance(value, Decimal):
        found.append(float(value))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        found.append(float(value))
    return found


# ------------------------------------------------------------------ 送信


def _payload(**over):
    payload = {
        "kind": "other_acquisition",
        "code": "9999",
        "account_type": "特定",
        "broker": BROKER,
        "shares": 100,
        "price": 800,
        "event_date": d(-5).isoformat(),
    }
    payload.update(over)
    return payload


def _post(client, **over):
    return client.post("/api/v1/stock-events", json=_payload(**over))


def _setup_acquisition(client, db):
    _seed_stock(db)
    _seed_broker(db)
    resp = _post(client)
    assert resp.status_code == 201, resp.text
    return _acquisition_event(db)


# ------------------------------------------------------------------- 基本


def test_other_acquisition_on_empty_key_creates_holding(client, db):
    _seed_stock(db)
    _seed_broker(db)
    resp = _post(client)
    assert resp.status_code == 201, resp.text
    # 保有の無いキーでは新規の保有として導出される: 100株@800。
    _assert_holding(db, 100, 800, account_type="特定", broker=BROKER)

    event = _acquisition_event(db)
    assert event["delta_shares"] == 100
    assert float(event["price"]) == pytest.approx(800)
    # 対ではない単一イベント: event_group_id は持たない。
    assert event["event_group_id"] is None
    assert event["event_date"] == d(-5)
    assert event["account_type"] == "特定"
    assert event["broker"] == BROKER
    assert event["voided_at"] is None


def test_other_acquisition_mixes_into_weighted_average(client, db):
    # 新モデルイベントを持つキー（買い連動 100株@900）に
    # 100株@700 を追加すると 200株@800（加重平均）になる。
    _seed_stock(db)
    _seed_broker(db)
    services.create_buy(
        db, code="9999", name="テスト銘柄", avg_price=900, shares=100,
        policy=None, trigger_note=None, note=None,
        status="約定済", account_type="特定", broker=BROKER,
        executed_date=d(-10), executed_shares=100,
    )
    db.commit()
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER)
    resp = _post(client, price=700)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 200, 800, account_type="特定", broker=BROKER)
    # 新モデルイベントがあるキーには開始基点を置かない。
    assert [e for e in _events(db) if e["kind"] == "baseline"] == []


def test_other_acquisition_on_holding_only_key_places_starting_baseline(
        client, db):
    # 保有行だけのキーは、開始基点を置いてから記録する。
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, avg_price=900, shares=100)
    resp = _post(client, price=700)
    assert resp.status_code == 201, resp.text
    # 基点 100株@900 に 100株@700 が混ざり 200株@800。
    _assert_holding(db, 200, 800, account_type="特定", broker=BROKER)

    baselines = [e for e in _events(db) if e["kind"] == "baseline"]
    assert len(baselines) == 1
    baseline = baselines[0]
    assert baseline["event_date"] == d(-5) - datetime.timedelta(days=1)
    assert baseline["abs_shares"] == 100
    assert float(baseline["abs_avg_price"]) == pytest.approx(900)
    assert baseline["broker"] == BROKER


def test_other_acquisition_records_before_and_after(client, db):
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, avg_price=900, shares=100)
    resp = _post(client, price=700)
    assert resp.status_code == 201, resp.text
    event = _acquisition_event(db)
    assert event["shares_before"] == 100
    assert event["shares_after"] == 200
    assert float(event["avg_price_before"]) == pytest.approx(900)
    assert float(event["avg_price_after"]) == pytest.approx(800)


def test_other_acquisition_before_and_after_on_empty_key(client, db):
    _seed_stock(db)
    _seed_broker(db)
    resp = _post(client)
    assert resp.status_code == 201, resp.text
    event = _acquisition_event(db)
    assert event["shares_before"] == 0
    assert event["shares_after"] == 100
    assert event["avg_price_before"] is None
    assert float(event["avg_price_after"]) == pytest.approx(800)


def test_other_acquisition_price_zero_is_allowed(client, db):
    # 引き継いだ単価は0以上が有効（0円も登録できる）。
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, avg_price=900, shares=100)
    resp = _post(client, price=0)
    assert resp.status_code == 201, resp.text
    # (100株@900 + 100株@0) / 200株 = 450。
    _assert_holding(db, 200, 450, account_type="特定", broker=BROKER)
    event = _acquisition_event(db)
    assert float(event["price"]) == pytest.approx(0)


def test_other_acquisition_without_broker(client, db):
    # 証券会社は任意（未指定でも登録できる）。
    _seed_stock(db)
    resp = _post(client, broker=None)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 100, 800, account_type="特定", broker=None)
    event = _acquisition_event(db)
    assert event["broker"] is None


# ------------------------------------------------------------------- 検証


@pytest.mark.parametrize("shares", [0, -5, 10.5])
def test_other_acquisition_shares_must_be_positive_integer(client, db, shares):
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, avg_price=900, shares=100)
    resp = _post(client, shares=shares)
    assert resp.status_code == 422, resp.text
    assert _acquisition_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER)


def test_other_acquisition_shares_missing_is_422(client, db):
    _seed_stock(db)
    _seed_broker(db)
    payload = _payload()
    del payload["shares"]
    resp = client.post("/api/v1/stock-events", json=payload)
    assert resp.status_code == 422, resp.text
    assert _acquisition_events(db) == []
    assert _holding(db, account_type="特定", broker=BROKER) is None


def test_other_acquisition_price_missing_is_422(client, db):
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, avg_price=900, shares=100)
    payload = _payload()
    del payload["price"]
    resp = client.post("/api/v1/stock-events", json=payload)
    assert resp.status_code == 422, resp.text
    assert _acquisition_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER)


def test_other_acquisition_negative_price_is_422(client, db):
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, avg_price=900, shares=100)
    resp = _post(client, price=-1)
    assert resp.status_code == 422, resp.text
    assert _acquisition_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER)


def test_other_acquisition_account_type_outside_allowlist_is_422(client, db):
    _seed_stock(db)
    _seed_broker(db)
    resp = _post(client, account_type="一般")
    assert resp.status_code == 422, resp.text
    assert _acquisition_events(db) == []
    assert _holding(db, account_type="一般", broker=BROKER) is None


def test_other_acquisition_unregistered_broker_is_422(client, db):
    _seed_stock(db)
    _seed_broker(db)
    resp = _post(client, broker="未登録証券")
    assert resp.status_code == 422, resp.text
    assert _acquisition_events(db) == []
    assert _holding(db, account_type="特定", broker="未登録証券") is None


# ------------------------------------------------------------------- 一覧


def test_service_list_returns_other_acquisition_as_one_row(client, db):
    _setup_acquisition(client, db)
    rows = [dict(r) if not isinstance(r, dict) else r
            for r in services.list_stock_events(db)]
    rows = [r for r in rows if r.get("kind") == "other_acquisition"]
    assert len(rows) == 1, f"その他の取得が1行で現れません: {rows!r}"
    row = rows[0]
    assert row.get("code") == "9999"
    # 内容の材料: 株数と引き継いだ単価が行から分かる。
    text = repr(row)
    assert "100" in text
    assert "800" in text
    numbers = _numbers(row)
    assert any(abs(n - 100) < 1e-6 for n in numbers)
    assert any(abs(n - 800) < 1e-6 for n in numbers)


def _stock_events_panel(page):
    idx = page.index('id="panel-stock-events"')
    return page[idx:]


def test_history_page_renders_other_acquisition_row(client, db):
    seed_settings(db)
    _setup_acquisition(client, db)
    page = client.get("/orders-and-stock-events").text
    panel = _stock_events_panel(page)
    assert "その他の取得" in panel
    assert "100" in panel, "内容に株数が含まれません"
    assert "800" in panel, "内容に引き継いだ単価が含まれません"
    # 空状態注記はその場更新のため常設するが、行があるときは
    # hidden で表示されない（#832）。
    assert 'id="stock-events-none-note" hidden' in panel


# ---------------------------------------------------------- 追加ダイアログ


def test_history_dialog_offers_other_acquisition_with_its_fields(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    panel = _stock_events_panel(page)
    # 種別セレクトに「その他の取得」（値 other_acquisition）が加わる。
    assert 'value="other_acquisition"' in panel, (
        "種別セレクトにその他の取得がありません"
    )
    assert "その他の取得" in panel
    # その他の取得の項目群: 引き継いだ単価の入力（name="price"）が
    # ダイアログ内にある。
    assert "引き継いだ単価" in panel, "引き継いだ単価の項目がありません"
    assert 'name="price"' in panel, "引き継いだ単価の入力欄がありません"


# ------------------------------------------------------------------- 削除


def test_delete_preview_and_delete_restores_state_before_acquisition(
        client, db):
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, avg_price=900, shares=100)
    resp = _post(client, price=700)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 200, 800, account_type="特定", broker=BROKER)
    event = _acquisition_event(db)

    resp = client.post(
        f"/api/v1/stock-events/{event['id']}/delete-preview")
    assert resp.status_code == 200, resp.text
    numbers = _numbers(resp.json())
    # 影響: 株数 200→100、平均取得単価 800→900。
    for expected in (200, 100, 800, 900):
        assert any(abs(n - expected) < 1e-6 for n in numbers), (
            f"プレビューに {expected} が含まれません: {resp.text}"
        )
    # プレビューは状態を変えない。
    _assert_holding(db, 200, 800, account_type="特定", broker=BROKER)
    assert _acquisition_event(db)["voided_at"] is None

    resp = client.delete(f"/api/v1/stock-events/{event['id']}")
    assert resp.status_code == 204, resp.text
    row = db.execute(
        "SELECT * FROM holding_events WHERE id = %s", (event["id"],)
    ).fetchone()
    assert row["voided_at"] is not None
    # 取得前の状態に戻る。
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER)


def test_delete_other_acquisition_on_empty_key_removes_holding(client, db):
    event = _setup_acquisition(client, db)
    _assert_holding(db, 100, 800, account_type="特定", broker=BROKER)
    resp = client.delete(f"/api/v1/stock-events/{event['id']}")
    assert resp.status_code == 204, resp.text
    row = db.execute(
        "SELECT * FROM holding_events WHERE id = %s", (event["id"],)
    ).fetchone()
    assert row["voided_at"] is not None
    assert _holding(db, account_type="特定", broker=BROKER) is None


# ------------------------------------------------- 同日の先行差分（要対応1）


def test_other_acquisition_same_day_after_buy_records_before_after(
        client, db):
    # ケースA: 同日に買い100株@900があるキーへ同日にその他の取得
    # 100株@700を登録すると、記録される before/after は導出の処理順
    # （同日の差分は記録順）での直前・直後、すなわち
    # (100株, 900円) -> (200株, 800円) でなければならない。
    _seed_stock(db)
    _seed_broker(db)
    services.create_buy(
        db, code="9999", name="テスト銘柄", avg_price=900, shares=100,
        policy=None, trigger_note=None, note=None,
        status="約定済", account_type="特定", broker=BROKER,
        executed_date=d(-5), executed_shares=100,
    )
    db.commit()
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER)
    resp = _post(client, price=700)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 200, 800, account_type="特定", broker=BROKER)
    event = _acquisition_event(db)
    assert event["shares_before"] == 100
    assert event["shares_after"] == 200
    assert float(event["avg_price_before"]) == pytest.approx(900)
    assert float(event["avg_price_after"]) == pytest.approx(800)


def test_other_acquisition_same_day_second_acquisition_records_before_after(
        client, db):
    # ケースB: 同日にその他の取得100株@800、続けて100株@600を登録
    # すると、2件目の before/after は (100株, 800円) -> (200株, 700円)
    # でなければならない。
    _seed_stock(db)
    _seed_broker(db)
    resp = _post(client, price=800)
    assert resp.status_code == 201, resp.text
    resp = _post(client, price=600)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 200, 700, account_type="特定", broker=BROKER)
    events = _acquisition_events(db)
    assert len(events) == 2
    second = events[1]
    assert second["shares_before"] == 100
    assert second["shares_after"] == 200
    assert float(second["avg_price_before"]) == pytest.approx(800)
    assert float(second["avg_price_after"]) == pytest.approx(700)
