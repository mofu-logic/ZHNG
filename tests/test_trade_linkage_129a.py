"""Issue #129 分割PR 129a: 売買登録の約定ベース連動（新モデル）。

仕様書（lifecycle-spec-consolidated）§3.1・§2.1〜§2.5 と Issue #129、
および 129a の分割仕様が定める契約を、実装に先立って失敗するテストで
固定する。対象はサービス層（web/app/services.py の create_buy /
create_sale）と API（web/app/main.py の /api/v1/buys・/api/v1/sales）、
履歴画面（/orders-and-stock-events）の表示:

1. 口座区分を指定した買い・売りは、約定した分だけを差分イベントとして
   holding_events に積む（kind は buy / sell、event_date は約定日、
   delta_shares は符号付き、買いイベントは price に約定単価、
   source_type / source_id は元の取引、broker は取引の証券会社）。
   保有への反映は derivation.rebuild_holdings 経由とし、旧連動
   （holdings の直接書き換え）はこの経路では使わない。
2. 買いは一部約定でも約定株数分だけ反映する（現行の非対称の解消）。
3. 約定株数が注文株数を超える登録はエラー（買い・売り共通。
   API は 422、登録自体をしない）。サービス層では LinkageError。
4. 約定日が未来日の登録はエラー（422、登録しない）。
   「今日」の基準は JST。
5. 売りのカバー判定は、登録時にその売りの発生時点（約定日）までの
   導出で判定する: 新モデルイベントを持つキーは発生日以前のイベント
   （同日の既存イベントは記録順で先）から導出した株数、持たない
   キーは現在の holdings 行の株数を使う。不足する場合は 422。
6. 状態（注文中／一部約定／約定済）は保存値ではなく注文株数と
   約定株数から導出して返す（API の status と履歴画面の表示）。
   約定株数 0 は注文中、注文株数未満は一部約定、以上は約定済。
   既存行（executed_shares が NULL の旧データ）の表示は従来どおり
   保存された状態を返す。
7. 売買の登録で証券会社（broker）を受け付ける: 任意項目で、
   brokers マスタに登録済みの名前だけを許可し、未登録の名前は
   422 相当の検証エラーにする。取引レコードとイベントに証券会社を
   持たせる。履歴画面の購入・売却フォームに証券会社の選択欄
   （マスタから選択、空＝未指定）を追加する。
8. 口座区分なしの登録は従来どおりイベントを生まない。

Red の確認（想定）: 現行実装は旧連動のため、新モデルイベントの項目
（event_date / price / broker）・一部約定の買い・約定超過と未来日の
買い検証・発生時点でのカバー判定・状態導出・broker 検証とフォーム
選択欄が無く、各テストはそれらのアサーションで失敗する想定。
口座区分なし・旧データ表示・従来型カバー不足のガードテストは
現行でも合格し、実装後の回帰防止として残す。
"""
import datetime

import pytest

from app import services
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


def _seed_broker(db, name=BROKER):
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


def _seed_event(db, code="9999", account_type="特定", broker=None,
                kind="buy", on=None, delta=None, price=None,
                abs_shares=None, abs_avg_price=None,
                source_type="buy_lot", source_id=1):
    """新モデルイベント（event_date が NULL でない行）を直接積む。"""
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, price, abs_shares,"
        " abs_avg_price, event_date)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (code, account_type, broker, kind, source_type, source_id,
         delta, price, abs_shares, abs_avg_price, on),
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


def _buy_kwargs(**over):
    kwargs = dict(
        code="9999", name="テスト銘柄", avg_price=1000, shares=100,
        purchase_date=None, policy=None, trigger_note=None, note=None,
        status="約定済", account_type="特定",
        executed_date=d(-10), executed_shares=100,
    )
    kwargs.update(over)
    return kwargs


def _sale_kwargs(**over):
    kwargs = dict(
        code="9999", name="テスト銘柄", buy_price=800, sell_price=1200,
        sell_shares=100, executed_shares=30, order_start_date=None,
        executed_date=d(-5), profit=None, status="自動", memo=None,
        account_type="特定",
    )
    kwargs.update(over)
    return kwargs


# ------------------------------------------------------- サービス層: 連動


def test_service_partial_buy_links_only_executed_shares(db):
    _seed_stock(db)
    row = services.create_buy(
        db, **_buy_kwargs(status="一部約定", executed_shares=30)
    )
    db.commit()
    holding = _holding(db)
    assert holding is not None
    assert holding["shares"] == 30
    assert float(holding["avg_price"]) == 1000.0
    events = _events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "buy"
    assert ev["event_date"] == d(-10)
    assert ev["delta_shares"] == 30
    assert float(ev["price"]) == 1000.0
    assert ev["source_type"] == "buy_lot"
    assert ev["source_id"] == row["id"]


def test_service_buy_over_executed_raises_and_registers_nothing(db):
    _seed_stock(db)
    with pytest.raises(services.LinkageError):
        services.create_buy(
            db, **_buy_kwargs(shares=50, executed_shares=80)
        )
    db.rollback()
    assert db.execute("SELECT * FROM buy_lots").fetchall() == []
    assert _events(db) == []
    assert _holding(db) is None


def test_service_sale_over_executed_raises_and_registers_nothing(db):
    _seed_stock(db)
    _seed_holding(db, shares=500, avg_price=800)
    with pytest.raises(services.LinkageError):
        services.create_sale(
            db, **_sale_kwargs(sell_shares=50, executed_shares=80)
        )
    db.rollback()
    assert db.execute("SELECT * FROM sales").fetchall() == []
    assert _events(db) == []
    assert _holding(db)["shares"] == 500


def test_service_buy_future_executed_date_raises(db):
    _seed_stock(db)
    with pytest.raises(services.LinkageError):
        services.create_buy(
            db, **_buy_kwargs(executed_date=d(1), executed_shares=10)
        )
    db.rollback()
    assert db.execute("SELECT * FROM buy_lots").fetchall() == []
    assert _events(db) == []


def test_service_sale_future_executed_date_raises(db):
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    with pytest.raises(services.LinkageError):
        services.create_sale(
            db, **_sale_kwargs(executed_date=d(1), executed_shares=10)
        )
    db.rollback()
    assert db.execute("SELECT * FROM sales").fetchall() == []
    assert _events(db) == []


# ------------------------------------------------------------ API: 連動


def test_api_full_buy_creates_new_model_event_and_holding_with_broker(
        client, db):
    _seed_stock(db)
    _seed_broker(db)
    r = client.post("/api/v1/buys", json=_buy_payload(broker=BROKER))
    assert r.status_code == 201
    assert r.json().get("broker") == BROKER
    lot = db.execute("SELECT * FROM buy_lots").fetchone()
    assert lot["broker"] == BROKER
    holding = _holding(db, broker=BROKER)
    assert holding is not None
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 1000.0
    events = _events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "buy"
    assert ev["event_date"] == d(-10)
    assert ev["delta_shares"] == 100
    assert float(ev["price"]) == 1000.0
    assert ev["source_type"] == "buy_lot"
    assert ev["source_id"] == lot["id"]
    assert ev["broker"] == BROKER
    assert ev["account_type"] == "特定"


def test_api_partial_buy_links_only_executed_and_weighted_average(
        client, db):
    _seed_stock(db)
    r1 = client.post("/api/v1/buys", json=_buy_payload(
        executed_date=d(-20).isoformat()))
    assert r1.status_code == 201
    r2 = client.post("/api/v1/buys", json=_buy_payload(
        avg_price=2000, executed_shares=50,
        executed_date=d(-10).isoformat()))
    assert r2.status_code == 201
    # 注文100・約定50なので、渡した保存値ではなく導出された状態を返す。
    assert r2.json()["status"] == "一部約定"
    holding = _holding(db)
    assert holding["shares"] == 150
    # (1000*100 + 2000*50) / 150
    assert float(holding["avg_price"]) == pytest.approx(200000 / 150)
    events = _events(db)
    assert [ev["delta_shares"] for ev in events] == [100, 50]
    assert events[1]["event_date"] == d(-10)
    assert float(events[1]["price"]) == 2000.0
    assert events[1]["source_type"] == "buy_lot"
    assert events[1]["source_id"] == r2.json()["id"]


def test_api_buy_zero_executed_links_nothing(client, db):
    _seed_stock(db)
    r = client.post("/api/v1/buys", json=_buy_payload(
        executed_shares=0, executed_date=d(-10).isoformat()))
    assert r.status_code == 201
    assert r.json()["status"] == "注文中"
    assert _holding(db) is None
    assert _events(db) == []


def test_api_buy_on_legacy_holding_adds_executed_shares(client, db):
    # 新モデルイベントを持たない既存の保有行へも、約定分だけが
    # 新モデルイベントとして積まれ、保有に反映される。
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    r = client.post("/api/v1/buys", json=_buy_payload(
        avg_price=1000, executed_shares=50))
    assert r.status_code == 201
    holding = _holding(db)
    assert holding["shares"] == 150
    assert float(holding["avg_price"]) == pytest.approx(
        (800 * 100 + 1000 * 50) / 150)
    events = _events(db)
    sell_or_buy = [ev for ev in events if ev["kind"] == "buy"]
    assert sell_or_buy
    assert sell_or_buy[-1]["delta_shares"] == 50
    assert sell_or_buy[-1]["event_date"] == d(-10)


def test_api_partial_sale_links_by_executed_via_new_model(client, db):
    _seed_stock(db)
    _seed_event(db, kind="buy", on=d(-20), delta=100, price=800,
                source_type="buy_lot", source_id=1)
    _seed_holding(db, shares=100, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload())
    assert r.status_code == 201
    holding = _holding(db)
    assert holding["shares"] == 70
    assert float(holding["avg_price"]) == 800.0
    events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert len(events) == 1
    ev = events[0]
    assert ev["event_date"] == d(-5)
    assert ev["delta_shares"] == -30
    assert ev["source_type"] == "sale"
    assert ev["source_id"] == r.json()["id"]
    assert ev["account_type"] == "特定"


def test_api_buy_without_account_type_creates_no_event(client, db):
    _seed_stock(db)
    payload = _buy_payload()
    del payload["account_type"]
    r = client.post("/api/v1/buys", json=payload)
    assert r.status_code == 201
    assert _events(db) == []
    assert _holding(db) is None


def test_api_sale_without_account_type_creates_no_event(client, db):
    _seed_stock(db)
    payload = _sale_payload()
    del payload["account_type"]
    r = client.post("/api/v1/sales", json=payload)
    assert r.status_code == 201
    assert _events(db) == []


# ------------------------------------------------------- API: 検証エラー


def test_api_buy_executed_over_order_is_422_and_registers_nothing(
        client, db):
    _seed_stock(db)
    r = client.post("/api/v1/buys", json=_buy_payload(
        shares=50, executed_shares=80))
    assert r.status_code == 422
    assert db.execute("SELECT * FROM buy_lots").fetchall() == []
    assert _events(db) == []
    assert _holding(db) is None


def test_api_sale_executed_over_order_is_422_and_registers_nothing(
        client, db):
    _seed_stock(db)
    _seed_holding(db, shares=500, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload(
        sell_shares=50, executed_shares=80))
    assert r.status_code == 422
    assert db.execute("SELECT * FROM sales").fetchall() == []
    assert _events(db) == []
    assert _holding(db)["shares"] == 500


def test_api_buy_future_executed_date_is_422_and_registers_nothing(
        client, db):
    _seed_stock(db)
    r = client.post("/api/v1/buys", json=_buy_payload(
        executed_shares=10, executed_date=d(1).isoformat()))
    assert r.status_code == 422
    assert db.execute("SELECT * FROM buy_lots").fetchall() == []
    assert _events(db) == []
    assert _holding(db) is None


def test_api_sale_future_executed_date_is_422_and_registers_nothing(
        client, db):
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload(
        executed_shares=10, executed_date=d(1).isoformat()))
    assert r.status_code == 422
    assert db.execute("SELECT * FROM sales").fetchall() == []
    assert _events(db) == []
    assert _holding(db)["shares"] == 100


# ------------------------------------------- API: 売りのカバー判定（時点）


def test_api_sale_coverage_uses_derivation_up_to_executed_date(
        client, db):
    # 現在の保有（キャッシュ）は100株だが、売りの約定日 d(-20) の
    # 時点で導出できるのは先行する買いイベント50株だけ。
    _seed_stock(db)
    _seed_event(db, kind="buy", on=d(-30), delta=50, price=800,
                source_type="buy_lot", source_id=1)
    _seed_event(db, kind="buy", on=d(-10), delta=50, price=800,
                source_type="buy_lot", source_id=2)
    _seed_holding(db, shares=100, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload(
        executed_shares=80, executed_date=d(-20).isoformat()))
    assert r.status_code == 422
    assert db.execute("SELECT * FROM sales").fetchall() == []
    assert [ev for ev in _events(db) if ev["kind"] == "sell"] == []
    assert _holding(db)["shares"] == 100


def test_api_sale_coverage_at_date_allows_sale_covered_then(client, db):
    # 現在の保有は後の基点で40株に確定しているが、約定日 d(-20) の
    # 時点では100株あった。129d 以降は基点より前の売りとして選択
    # フローを経て登録でき、現在の保有は基点が正なので40株のまま。
    _seed_stock(db)
    _seed_event(db, kind="buy", on=d(-30), delta=100, price=800,
                source_type="buy_lot", source_id=1)
    _seed_event(db, kind="baseline", on=d(-5), delta=None, price=None,
                abs_shares=40, abs_avg_price=800,
                source_type="manual", source_id=None)
    _seed_holding(db, shares=40, avg_price=800)
    # 129d の選択フロー: 基点より前の売りはまず 409 で選択を
    # 求められ、基点に含まれていると選んで再送すると登録できる。
    r = client.post("/api/v1/sales", json=_sale_payload(
        executed_shares=80, executed_date=d(-20).isoformat()))
    assert r.status_code == 409
    assert db.execute("SELECT * FROM sales").fetchall() == []
    r = client.post("/api/v1/sales", json=_sale_payload(
        executed_shares=80, executed_date=d(-20).isoformat(),
        baseline_included=True))
    assert r.status_code == 201
    events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert len(events) == 1
    assert events[0]["delta_shares"] == -80
    assert events[0]["event_date"] == d(-20)
    holding = _holding(db)
    assert holding["shares"] == 40
    assert float(holding["avg_price"]) == 800.0


def test_api_sale_coverage_same_day_earlier_events_count(client, db):
    # 同日の既存イベントは記録順で先に処理されるため、その買いを
    # カバー判定に含める。
    _seed_stock(db)
    _seed_event(db, kind="buy", on=d(-10), delta=100, price=800,
                source_type="buy_lot", source_id=1)
    _seed_holding(db, shares=100, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload(
        executed_shares=80, executed_date=d(-10).isoformat()))
    assert r.status_code == 201
    assert _holding(db)["shares"] == 20
    events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert len(events) == 1
    assert events[0]["event_date"] == d(-10)


def test_api_sale_coverage_without_new_model_events_uses_current_holding(
        client, db):
    # 新モデルイベントを持たないキーは現在の holdings 行で判定し、
    # 約定分が差し引かれる。
    _seed_stock(db)
    _seed_holding(db, shares=100, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload())
    assert r.status_code == 201
    assert _holding(db)["shares"] == 70
    events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert len(events) == 1
    assert events[0]["event_date"] == d(-5)
    assert events[0]["delta_shares"] == -30


def test_api_sale_coverage_without_new_model_events_insufficient_is_422(
        client, db):
    _seed_stock(db)
    _seed_holding(db, shares=20, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload())
    assert r.status_code == 422
    assert db.execute("SELECT * FROM sales").fetchall() == []
    assert _events(db) == []
    assert _holding(db)["shares"] == 20


# ------------------------------------------------------------ API: 状態導出


def test_api_buy_status_derived_from_executed_shares(client, db):
    cases = [
        ("9101", 0, "約定済", "注文中"),
        ("9102", 30, "約定済", "一部約定"),
        ("9103", 100, "注文中", "約定済"),
    ]
    for code, executed, given, expected in cases:
        _seed_stock(db, code)
        r = client.post("/api/v1/buys", json=_buy_payload(
            code=code, executed_shares=executed, status=given))
        assert r.status_code == 201, code
        assert r.json()["status"] == expected, code
    listed = {row["code"]: row["status"]
              for row in client.get("/api/v1/buys").json()}
    for code, _executed, _given, expected in cases:
        assert listed[code] == expected, code


def test_api_sale_status_derived_from_executed_shares(client, db):
    cases = [
        ("9201", 0, "約定済", "注文中"),
        ("9202", 30, "約定済", "一部約定"),
        ("9203", 100, "注文中", "約定済"),
    ]
    for code, executed, given, expected in cases:
        _seed_stock(db, code)
        _seed_holding(db, code=code, shares=100, avg_price=800)
        r = client.post("/api/v1/sales", json=_sale_payload(
            code=code, executed_shares=executed, status=given))
        assert r.status_code == 201, code
        assert r.json()["status"] == expected, code
    listed = {row["code"]: row["status"]
              for row in client.get("/api/v1/sales").json()}
    for code, _executed, _given, expected in cases:
        assert listed[code] == expected, code


def test_history_page_shows_derived_status_for_partial_buy(client, db):
    _seed_stock(db)
    r = client.post("/api/v1/buys", json=_buy_payload(executed_shares=30))
    assert r.status_code == 201
    html = client.get("/orders-and-stock-events").text
    assert '<span class="tag">一部約定</span>' in html


def test_api_legacy_buy_row_status_is_returned_as_stored(client, db):
    # executed_shares が NULL の旧データは従来どおり保存値を返す。
    _seed_stock(db)
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, executed_shares, executed_date)"
        " VALUES ('9999', 'テスト銘柄', 1000, 100, '約定済', '特定',"
        " NULL, %s)",
        (d(-30),),
    )
    db.commit()
    rows = client.get("/api/v1/buys").json()
    assert rows[0]["status"] == "約定済"


def test_api_legacy_sale_row_status_is_returned_as_stored(client, db):
    _seed_stock(db)
    db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price, sell_shares,"
        " executed_shares, status, account_type, executed_date)"
        " VALUES ('9999', 'テスト銘柄', 800, 1200, 100, NULL, '約定済',"
        " '特定', %s)",
        (d(-30),),
    )
    db.commit()
    rows = client.get("/api/v1/sales").json()
    assert rows[0]["status"] == "約定済"


# ------------------------------------------------------------ 証券会社


def test_openapi_trades_carry_broker(client, db):
    doc = client.get("/openapi.json").json()
    schemas = doc["components"]["schemas"]
    for name in ("BuyIn", "SaleIn", "BuyOut", "SaleOut"):
        assert "broker" in schemas[name]["properties"], name


def test_api_buy_with_unregistered_broker_is_422_and_registers_nothing(
        client, db):
    _seed_stock(db)
    _seed_broker(db)
    r = client.post("/api/v1/buys", json=_buy_payload(broker="未登録証券"))
    assert r.status_code == 422
    assert db.execute("SELECT * FROM buy_lots").fetchall() == []
    assert _events(db) == []
    assert _holding(db) is None


def test_api_sale_with_unregistered_broker_is_422_and_registers_nothing(
        client, db):
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, shares=100, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload(broker="未登録証券"))
    assert r.status_code == 422
    assert db.execute("SELECT * FROM sales").fetchall() == []
    assert _events(db) == []
    assert _holding(db)["shares"] == 100


def test_api_sale_with_registered_broker_links_broker_key(client, db):
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, shares=100, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload(broker=BROKER))
    assert r.status_code == 201
    assert r.json().get("broker") == BROKER
    sale = db.execute("SELECT * FROM sales").fetchone()
    assert sale["broker"] == BROKER
    assert _holding(db, broker=BROKER)["shares"] == 70
    events = [ev for ev in _events(db) if ev["kind"] == "sell"]
    assert len(events) == 1
    assert events[0]["broker"] == BROKER
    assert events[0]["event_date"] == d(-5)
    assert events[0]["delta_shares"] == -30


def test_api_buy_broker_keys_are_separate_holdings(client, db):
    _seed_stock(db)
    _seed_broker(db)
    _seed_broker(db, OTHER_BROKER)
    _seed_holding(db, broker=OTHER_BROKER, shares=100, avg_price=800)
    r = client.post("/api/v1/buys", json=_buy_payload(
        broker=BROKER, executed_shares=50))
    assert r.status_code == 201
    own = _holding(db, broker=BROKER)
    assert own is not None
    assert own["shares"] == 50
    assert float(own["avg_price"]) == 1000.0
    other = _holding(db, broker=OTHER_BROKER)
    assert other["shares"] == 100
    assert float(other["avg_price"]) == 800.0


def test_history_forms_have_broker_select_from_master(client, db):
    _seed_broker(db)
    html = client.get("/orders-and-stock-events").text
    buy_form = html.split('id="buy-form"', 1)[1].split("</form>", 1)[0]
    sell_form = html.split('id="sell-form"', 1)[1].split("</form>", 1)[0]
    for form in (buy_form, sell_form):
        assert 'name="broker"' in form
        assert '<option value="">' in form
        assert f'<option value="{BROKER}">' in form
