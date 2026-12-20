"""Issue #155（メンテナンスイベント M1・M2・S2）: 保有イベント一覧の
証券会社絞り込みと、保有・保有イベント API 応答の新モデル項目。

仕様（正）はメンテナンスイベント点検結果
（maintenance-event-2026-12-01）の M1・M2・S2:

- M2: 保有イベント一覧（GET /api/v1/holdings/{id}/events）は
  保有行のキー（銘柄 × 口座区分 × 証券会社）で絞る。同一銘柄 ×
  同一口座区分を複数証券会社で持つとき、片方の保有行の履歴に
  他社のイベントが混ざらない。証券会社未指定（NULL）のキーも
  IS NOT DISTINCT FROM の意味で正しく絞る（NULL 同士だけが一致し、
  名前のある証券会社のイベントは混ざらない）。
- M1＋S2: 保有イベントの API 応答（HoldingEventOut）に台帳の
  新モデル項目 broker / event_date / abs_shares / abs_avg_price /
  price / corrects_event_id / voided_at / not_in_baseline が含まれる。
  基点イベントでは abs_shares / abs_avg_price に実値が入り、
  event_date は基点の日付を返す。保有の応答（HoldingOut）にも
  broker が含まれる。
Red の確認（想定）: 現行実装では list_holding_events が
code + account_type だけで絞るため他社のイベントが混ざり、
HoldingEventOut / HoldingOut に新モデル項目が無いため、
各テストは「件数が多い（絞り込みが効いていない）」「項目が無い」
という期待した理由で失敗する想定。
セットアップ由来のエラー（DB 接続・スキーマ・登録の失敗）では
失敗しないこと。
"""
import datetime

from conftest import seed_stock_holding

from app.config import JST
from app.core.linkage import _record_baseline_event, _record_delta_event

TODAY = datetime.datetime.now(JST).date()
BASELINE_DATE = datetime.date(2026, 1, 31)
BROKER_A = "テスト証券"
BROKER_B = "他証券"


# ------------------------------------------------------------ seed 補助


def _seed_stock(db, code="9999"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト銘柄', '東証') ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.commit()


def _seed_broker(db, name):
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def _seed_key(db, broker, shares, avg_price, code="9999",
              account_type="特定"):
    """1キー（銘柄 × 口座区分 × 証券会社）の保有行と、そのキーの
    基点イベントを置く。基点は既存ヘルパー _record_baseline_event
    で記録する（本番の基点設置と同じ形: abs_* と event_date のみ、
    差分・前後は NULL）。"""
    _seed_stock(db, code)
    if broker is not None:
        _seed_broker(db, broker)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, %s, %s, %s, %s)",
        (code, account_type, broker, avg_price, shares),
    )
    db.commit()
    _record_baseline_event(
        db, code=code, account_type=account_type, broker=broker,
        shares=shares, avg_price=avg_price, event_date=BASELINE_DATE,
    )
    db.commit()


def _record_buy_delta(db, broker, code="9999", account_type="特定"):
    """1キーの基点の後に立つ買い連動の差分イベントを、既存ヘルパー
    _record_delta_event で記録する（100株 @800 の基点に +50株 @1000）。"""
    _record_delta_event(
        db, code=code, account_type=account_type, broker=broker,
        kind="buy", source_type="buy_lot", source_id=1,
        delta_shares=50, price=1000,
        event_date=datetime.date(2026, 2, 10),
        before=(100, 800), after=(150, 866),
    )
    db.commit()


def _holding(db, broker, code="9999", account_type="特定"):
    row = db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()
    assert row is not None, f"holding not seeded for broker={broker!r}"
    return row


def _events(client, holding_id):
    r = client.get(f"/api/v1/holdings/{holding_id}/events")
    assert r.status_code == 200, r.text
    return r.json()


def _add_holding(client, db, **over):
    # Issue #520: 手動追加は登録済み証券会社の指定が必須。
    _seed_broker(db, BROKER_A)
    payload = {
        "code": "9999",
        "broker": BROKER_A,
        "account_type": "特定",
        "avg_price": 800,
        "shares": 100,
    }
    payload.update(over)
    r = client.post("/api/v1/holdings", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------- M2: 証券会社で絞る


def test_events_filtered_by_broker(client, db):
    # 同一銘柄 × 同一口座区分を2つの証券会社で持ち、それぞれに
    # 基点イベントがある状態で、片方の履歴はその証券会社の
    # イベントだけを返す。
    _seed_key(db, BROKER_A, shares=100, avg_price=800)
    _seed_key(db, BROKER_B, shares=200, avg_price=900)

    events = _events(client, _holding(db, BROKER_A)["id"])
    assert len(events) == 1, (
        f"証券会社で絞られず他社のイベントが混ざっています: {events}"
    )
    assert events[0]["kind"] == "baseline"


def test_events_filtered_by_the_other_broker(client, db):
    _seed_key(db, BROKER_A, shares=100, avg_price=800)
    _seed_key(db, BROKER_B, shares=200, avg_price=900)

    events = _events(client, _holding(db, BROKER_B)["id"])
    assert len(events) == 1, (
        f"証券会社で絞られず他社のイベントが混ざっています: {events}"
    )
    assert events[0]["kind"] == "baseline"


def test_events_filtered_for_null_broker(client, db):
    # 証券会社未指定（NULL）のキー: IS NOT DISTINCT FROM の意味で
    # NULL のイベントだけが返り、名前のある証券会社のイベントは
    # 混ざらない（逆に、名前のある側にも NULL のイベントは混ざらない）。
    _seed_key(db, None, shares=50, avg_price=700)
    _seed_key(db, BROKER_A, shares=100, avg_price=800)

    events = _events(client, _holding(db, None)["id"])
    assert len(events) == 1, (
        f"NULL キーで絞られず他社のイベントが混ざっています: {events}"
    )
    assert events[0]["kind"] == "baseline"

    events_a = _events(client, _holding(db, BROKER_A)["id"])
    assert len(events_a) == 1, (
        f"名前のあるキーに NULL のイベントが混ざっています: {events_a}"
    )


def test_events_filtered_include_only_own_broker_delta_events(client, db):
    # 基点だけでなく差分イベントもキーで絞る: A社にだけ買い連動が
    # あるとき、A社の履歴は基点＋買いの2件、B社は基点の1件だけ。
    _seed_key(db, BROKER_A, shares=100, avg_price=800)
    _seed_key(db, BROKER_B, shares=200, avg_price=900)
    _record_buy_delta(db, BROKER_A)

    events_a = _events(client, _holding(db, BROKER_A)["id"])
    assert [e["kind"] for e in events_a] == ["buy", "baseline"], events_a

    events_b = _events(client, _holding(db, BROKER_B)["id"])
    assert [e["kind"] for e in events_b] == ["baseline"], events_b


# --------------------------------------- M1＋S2: API 応答の新モデル項目

NEW_EVENT_FIELDS = (
    "broker", "event_date", "abs_shares", "abs_avg_price", "price",
    "corrects_event_id", "voided_at", "not_in_baseline",
)


def test_holding_event_response_includes_new_model_fields(client, db):
    _seed_stock(db)
    created = _add_holding(client, db)

    events = _events(client, created["id"])
    assert len(events) == 1
    for field in NEW_EVENT_FIELDS:
        assert field in events[0], (
            f"HoldingEventOut に {field} がありません: "
            f"{sorted(events[0])}"
        )


def test_baseline_event_response_carries_absolute_values(client, db):
    # 基点イベントの応答では、差分・前後ではなく絶対値が実値で
    # 返る（M1 の API 側）。手動追加の基点は当日日付・指定した
    # 証券会社を持つ（#520）。
    _seed_stock(db)
    created = _add_holding(client, db, shares=100, avg_price=800)

    events = _events(client, created["id"])
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "baseline"
    assert "abs_shares" in ev and ev["abs_shares"] == 100, ev
    assert "abs_avg_price" in ev and float(ev["abs_avg_price"]) == 800.0, ev
    assert "event_date" in ev, ev
    assert str(ev["event_date"])[:10] == TODAY.isoformat(), ev
    assert "broker" in ev and ev["broker"] == BROKER_A, ev
    assert "price" in ev and ev["price"] is None, ev
    assert "corrects_event_id" in ev and ev["corrects_event_id"] is None, ev
    assert "not_in_baseline" in ev and ev["not_in_baseline"] is False, ev
    assert "voided_at" in ev and ev["voided_at"] is None, ev


def test_delta_event_response_carries_price_event_date_and_broker(
        client, db):
    # 差分イベントの応答にも broker / price / event_date が入り、
    # abs_* は持たない（NULL のまま返る）。
    _seed_key(db, BROKER_A, shares=100, avg_price=800)
    _record_buy_delta(db, BROKER_A)

    events = _events(client, _holding(db, BROKER_A)["id"])
    buy = next(e for e in events if e["kind"] == "buy")
    assert "broker" in buy and buy["broker"] == BROKER_A, buy
    assert "price" in buy and float(buy["price"]) == 1000.0, buy
    assert "event_date" in buy, buy
    assert str(buy["event_date"])[:10] == "2026-02-10", buy
    assert "abs_shares" in buy and buy["abs_shares"] is None, buy
    assert "abs_avg_price" in buy and buy["abs_avg_price"] is None, buy


def test_correction_event_response_carries_corrects_event_id(client, db):
    # 訂正イベントの応答では corrects_event_id が対象イベントを指し、
    # price / event_date も返る（S2: 台帳の列と応答を揃える）。
    seed_stock_holding(db)  # 9999 特定 100 @ 800（証券会社なし）
    buy = client.post(
        "/api/v1/buys",
        json={
            "code": "9999", "name": "テスト銘柄", "avg_price": 1000,
            "shares": 100, "executed_shares": 100,
            "executed_date": (TODAY - datetime.timedelta(days=20)).isoformat(),
            "status": "約定済", "account_type": "特定",
        },
    )
    assert buy.status_code == 201, buy.text
    lot_id = buy.json()["id"]
    primary = db.execute(
        "SELECT * FROM holding_events WHERE source_type = 'buy_lot'"
        " AND source_id = %s AND delta_shares IS NOT NULL"
        " ORDER BY id",
        (lot_id,),
    ).fetchone()
    assert primary is not None

    corr_date = TODAY - datetime.timedelta(days=19)
    r = client.post(
        f"/api/v1/buys/{lot_id}/corrections",
        json={
            "executed_date": corr_date.isoformat(),
            "executed_shares": 60,
            "price": 1100,
        },
    )
    assert r.status_code == 204, r.text

    holding = db.execute(
        "SELECT * FROM holdings WHERE code = '9999'"
        " AND account_type = '特定'"
    ).fetchone()
    events = _events(client, holding["id"])
    corrections = [e for e in events if e["kind"] == "correction"]
    assert len(corrections) == 1, events
    corr = corrections[0]
    assert "corrects_event_id" in corr, corr
    assert corr["corrects_event_id"] == primary["id"], corr
    assert "price" in corr and float(corr["price"]) == 1100.0, corr
    assert "event_date" in corr, corr
    assert str(corr["event_date"])[:10] == corr_date.isoformat(), corr
    assert "broker" in corr and corr["broker"] is None, corr


def test_holding_out_includes_broker(client, db):
    # #159 で単一保有 GET は廃止されたため、証券会社ありの保有に
    # ついて HoldingOut に broker が含まれることは OpenAPI の
    # HoldingOut スキーマで担保する（証券会社ありの保有を
    # HoldingOut で返す残存エンドポイントが無いため、値ではなく
    # スキーマ側に寄せる。同ファイルの
    # test_openapi_schemas_include_broker_and_new_event_fields と同型）。
    doc = client.get("/openapi.json").json()
    hout = doc["components"]["schemas"]["HoldingOut"]["properties"]
    assert "broker" in hout, (
        f"HoldingOut に broker がありません: {sorted(hout)}"
    )


def test_holding_out_broker_carries_specified_broker(client, db):
    # 手動追加の応答には指定した証券会社が入る（#520）。
    _seed_stock(db)
    created = _add_holding(client, db)
    assert "broker" in created, (
        f"HoldingOut に broker がありません: {sorted(created)}"
    )
    assert created["broker"] == BROKER_A, created


def test_zero_share_holding_create_returns_broker(client, db):
    # R1（レビュー所見）: 0株登録は0株基点で保有行が残らないため、
    # 応答はリクエストから組み立てるフォールバック経路を通る。
    # その応答も HoldingOut の必須項目 broker を含み、201 で
    # 指定した証券会社を返すこと（#520。修正前は応答検証エラーで
    # 500 になった経路）。
    _seed_stock(db)
    _seed_broker(db, BROKER_A)
    r = client.post(
        "/api/v1/holdings",
        json={
            "code": "9999",
            "broker": BROKER_A,
            "account_type": "特定",
            "avg_price": 800,
            "shares": 0,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert "broker" in body, (
        f"0株登録の応答に broker がありません: {sorted(body)}"
    )
    assert body["broker"] == BROKER_A, body
    assert body["shares"] == 0, body


def test_openapi_schemas_include_broker_and_new_event_fields(client, db):
    doc = client.get("/openapi.json").json()
    schemas = doc["components"]["schemas"]

    hout = schemas["HoldingOut"]["properties"]
    assert "broker" in hout, f"HoldingOut schema: {sorted(hout)}"

    ev = schemas["HoldingEventOut"]["properties"]
    for field in NEW_EVENT_FIELDS:
        assert field in ev, (
            f"HoldingEventOut schema に {field} がありません: "
            f"{sorted(ev)}"
        )
