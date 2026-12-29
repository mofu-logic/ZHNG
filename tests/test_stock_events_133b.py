"""Issue #133 分割PR 133b: 移動系株式イベント（移管・単価付け替え・銘柄変更）。

仕様（133b の分割仕様）が定める契約を、実装に先立って失敗するテストで
固定する。対象は POST /api/v1/stock-events の移動系3種、サービス層
list_stock_events、取引履歴画面（GET /orders-and-stock-events）の株式イベントタブ、
削除プレビュー／削除（133a の土台）:

1. API の kind は操作ごとに "transfer"（移管）/ "reprice"（単価
   付け替え）/ "code_change"（銘柄変更）を受け付ける。記録される
   対の2イベントはどちらも holding_events.kind='transfer' で、
   共通の event_group_id を持ち、操作の区別は source_type
   （'transfer' / 'reprice' / 'code_change'）に記録する。
   対の各イベントには、そのキーの導出の処理順での shares_before /
   shares_after / avg_price_before / avg_price_after を記録する。
2. 移管の入力は code / from_account_type / from_broker /
   to_account_type / to_broker / shares（正の整数）/ event_date
   （入庫日）。移管元キーから shares を減らし、移管先キーへ
   「導出の処理順で移管イベント直前の移管元キーの導出平均取得
   単価」を引き継いで加える。発生日は入庫日で両側そろえる。
   元・先キーが保有行だけ（新モデルイベントなし）の場合は
   開始基点を置いてから記録する。検証: 元と先が同じキーなら
   422、発生日時点の導出で移管元の株数が shares に満たなければ
   422、未登録 broker（元・先とも）や許可リスト外の
   account_type は 422。
3. 単価付け替えの入力は移管と同じ（event_date は払出日）。
   単価は引き継がず、サーバが「払出日以前で直近の」日次
   スナップショット（daily_snapshots）の終値を自動で引いて
   移管先イベントの price に記録する。応答（201）には使った
   終値とそのスナップショットの日付を used_price /
   used_price_date というキーで含める（キー名は本テストで
   固定する）。スナップショットがその銘柄に1件も無ければ 422。
   カバー判定・キー同一チェックは移管と同じ。
4. 銘柄変更（Issue #257 で銘柄単位へ作り替え）の入力は code
   （元の銘柄）/ new_code（新しい銘柄）/ event_date（効力発生
   日）/ allocated_shares（割り当てられた株数＝全口座・全証券
   会社の合計、正の整数）。口座・証券会社の指定は不要で、送ら
   れても無視する（他の種別で無関係な欄を無視する既存の流儀。
   ただし account_type の許可リスト検証はスキーマ側で従来どおり
   効く）。対象は効力発生日直前に保有があるその銘柄の全キー
   （保有行のみのキーとイベント列から導出されるキーの両方）で、
   各キーの保有を終了させ（全株を減らす）、新キー（new_code×
   同じ口座×同じ証券会社）へ、allocated_shares を旧株数に比例
   配分し、取得金額（旧株数×平均取得単価）をキーごとに引き継
   いで開始する（平均取得単価＝取得金額÷配分株数）。比例配分で
   端数が出る場合は 422 で何も記録しない。全キーの移行は1つの
   event_group_id で記録する。移行先キーに既存保有があれば平均
   取得単価に混ざる。新銘柄の銘柄解決は売買登録と同じ（既存
   stocks→J-Quantsマスタ→相場表由来マスタ、失敗は 502 で
   登録自体を中止）。
   検証: new_code が code と同じなら 422、対象キーが1つも無い
   （直前の保有なし）なら 422。単一キーでは従来と同じ結果に
   なる。
5. 一覧: list_stock_events と GET /orders-and-stock-events の株式イベントタブで
   対は1行にまとめて表示され、種別は操作ごとに「移管」
   「単価付け替え」「銘柄変更」と表示される。内容には移管・
   付け替えなら「元キー → 先キー、株数」（付け替えは単価も）、
   銘柄変更なら「元コード → 新コード（全口座・全証券会社）、
   割当株数（合計）」が含まれ、口座・証券会社列も全キー一括で
   あることが分かる表示になる。
6. 削除: 対（銘柄変更では全キー分）の片側のイベント id で
   プレビュー／削除してもグループ全体が同時に void され、
   全キーが再構築されて元の状態に戻る。

Red の確認（想定）: 現行実装の POST /api/v1/stock-events は
kind="ratio" 以外を 422 で弾くため、移動系の登録・一覧・削除の
各テストはそのアサーションで失敗する想定。
"""
import datetime
from decimal import Decimal

import pytest

from conftest import seed_settings

from app import stock_resolve
from app import services
from app.config import JST

TODAY = datetime.datetime.now(JST).date()
BROKER_FROM = "テスト証券"
BROKER_TO = "サブ証券"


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


def _seed_broker(db, name):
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


def _seed_snapshot(db, code="9999", snap_date=None, close_price=1500):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, %s, %s)",
        (code, snap_date, close_price),
    )
    db.commit()


def _seed_from_holding(db, shares=100, avg_price=900):
    _seed_stock(db)
    _seed_broker(db, BROKER_FROM)
    _seed_broker(db, BROKER_TO)
    _seed_holding(db, account_type="特定", broker=BROKER_FROM,
                  avg_price=avg_price, shares=shares)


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


def _transfer_events(db, code="9999"):
    return [e for e in _events(db, code) if e["kind"] == "transfer"]


def _pair(db, code="9999"):
    rows = _transfer_events(db, code)
    assert len(rows) == 2, f"対の2イベントが記録されていません: {rows!r}"
    return rows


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


def _transfer_payload(**over):
    payload = {
        "kind": "transfer",
        "code": "9999",
        "from_account_type": "特定",
        "from_broker": BROKER_FROM,
        "to_account_type": "NISA",
        "to_broker": BROKER_TO,
        "shares": 40,
        "event_date": d(-5).isoformat(),
    }
    payload.update(over)
    return payload


def _post_transfer(client, **over):
    return client.post(
        "/api/v1/stock-events", json=_transfer_payload(**over))


def _code_change_payload(**over):
    # #257: 銘柄変更は銘柄単位で、口座・証券会社は指定しない。
    payload = {
        "kind": "code_change",
        "code": "9999",
        "new_code": "8888",
        "event_date": d(-5).isoformat(),
        "allocated_shares": 50,
    }
    payload.update(over)
    return payload


def _post_code_change(client, **over):
    return client.post(
        "/api/v1/stock-events", json=_code_change_payload(**over))


def _setup_transfer(client, db):
    _seed_from_holding(db)
    resp = _post_transfer(client)
    assert resp.status_code == 201, resp.text
    return _pair(db)


# ------------------------------------------------------------------- 移管


def test_transfer_moves_shares_inheriting_avg_price(client, db):
    _seed_from_holding(db)
    resp = _post_transfer(client)
    assert resp.status_code == 201, resp.text
    # 元 100株@900 から 40株: 元 60株@900・先 40株@900。
    _assert_holding(db, 60, 900, account_type="特定", broker=BROKER_FROM)
    _assert_holding(db, 40, 900, account_type="NISA", broker=BROKER_TO)

    from_event, to_event = _pair(db)
    for event in (from_event, to_event):
        assert event["source_type"] == "transfer"
        assert event["event_date"] == d(-5)
        assert event["voided_at"] is None
    # 対は共通の event_group_id を持つ。
    assert from_event["event_group_id"]
    assert from_event["event_group_id"] == to_event["event_group_id"]
    # 元側: 100→60、単価 900→900。
    assert from_event["account_type"] == "特定"
    assert from_event["broker"] == BROKER_FROM
    assert from_event["delta_shares"] == -40
    assert from_event["shares_before"] == 100
    assert from_event["shares_after"] == 60
    assert float(from_event["avg_price_before"]) == pytest.approx(900)
    assert float(from_event["avg_price_after"]) == pytest.approx(900)
    # 先側: 0→40、引き継いだ単価 900 で記録される。
    assert to_event["account_type"] == "NISA"
    assert to_event["broker"] == BROKER_TO
    assert to_event["delta_shares"] == 40
    assert to_event["shares_before"] == 0
    assert to_event["shares_after"] == 40
    assert float(to_event["avg_price_after"]) == pytest.approx(900)
    assert float(to_event["price"]) == pytest.approx(900)


def test_transfer_places_starting_baselines_for_holding_only_keys(client, db):
    # 元・先とも保有行だけのキーは、開始基点を置いてから記録する。
    _seed_from_holding(db)
    _seed_holding(db, account_type="NISA", broker=BROKER_TO,
                  avg_price=500, shares=10)
    resp = _post_transfer(client)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 60, 900, account_type="特定", broker=BROKER_FROM)
    # 先: (10株@500 + 40株@900) / 50株 = 820。
    _assert_holding(db, 50, 820, account_type="NISA", broker=BROKER_TO)

    baselines = [e for e in _events(db) if e["kind"] == "baseline"]
    by_key = {(e["account_type"], e["broker"]) for e in baselines}
    assert ("特定", BROKER_FROM) in by_key
    assert ("NISA", BROKER_TO) in by_key
    for baseline in baselines:
        assert baseline["event_date"] == d(-5) - datetime.timedelta(days=1)
    from_base = next(
        e for e in baselines
        if (e["account_type"], e["broker"]) == ("特定", BROKER_FROM))
    assert from_base["abs_shares"] == 100
    assert float(from_base["abs_avg_price"]) == pytest.approx(900)
    to_base = next(
        e for e in baselines
        if (e["account_type"], e["broker"]) == ("NISA", BROKER_TO))
    assert to_base["abs_shares"] == 10
    assert float(to_base["abs_avg_price"]) == pytest.approx(500)


def test_transfer_same_key_is_422(client, db):
    _seed_from_holding(db)
    resp = _post_transfer(
        client, to_account_type="特定", to_broker=BROKER_FROM)
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)


def test_transfer_insufficient_shares_is_422(client, db):
    _seed_from_holding(db, shares=30)
    resp = _post_transfer(client, shares=40)
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 30, 900, account_type="特定", broker=BROKER_FROM)
    assert _holding(db, account_type="NISA", broker=BROKER_TO) is None


@pytest.mark.parametrize("field", ["from_broker", "to_broker"])
def test_transfer_unregistered_broker_is_422(client, db, field):
    _seed_from_holding(db)
    resp = _post_transfer(client, **{field: "未登録証券"})
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)


@pytest.mark.parametrize("field", ["from_account_type", "to_account_type"])
def test_transfer_account_type_outside_allowlist_is_422(client, db, field):
    _seed_from_holding(db)
    resp = _post_transfer(client, **{field: "一般"})
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)


@pytest.mark.parametrize("shares", [0, -5])
def test_transfer_shares_must_be_positive(client, db, shares):
    _seed_from_holding(db)
    resp = _post_transfer(client, shares=shares)
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)


# ------------------------------------------------------------ 単価付け替え


def test_reprice_uses_latest_snapshot_on_or_before_event_date(client, db):
    _seed_from_holding(db)
    _seed_snapshot(db, snap_date=d(-10), close_price=1200)
    _seed_snapshot(db, snap_date=d(-7), close_price=1500)
    # 払出日より後のスナップショットは使わない。
    _seed_snapshot(db, snap_date=d(-3), close_price=9999)
    resp = _post_transfer(client, kind="reprice")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert float(body["used_price"]) == pytest.approx(1500)
    assert str(body["used_price_date"]) == d(-7).isoformat()

    _assert_holding(db, 60, 900, account_type="特定", broker=BROKER_FROM)
    # 先の平均は元単価 (900) ではなく付け替え単価 (1500) になる。
    _assert_holding(db, 40, 1500, account_type="NISA", broker=BROKER_TO)
    from_event, to_event = _pair(db)
    for event in (from_event, to_event):
        assert event["source_type"] == "reprice"
    assert from_event["event_group_id"] == to_event["event_group_id"]
    assert float(to_event["price"]) == pytest.approx(1500)
    assert to_event["shares_before"] == 0
    assert to_event["shares_after"] == 40
    assert float(to_event["avg_price_after"]) == pytest.approx(1500)
    assert from_event["shares_before"] == 100
    assert from_event["shares_after"] == 60


def test_reprice_prefers_snapshot_on_the_event_date(client, db):
    _seed_from_holding(db)
    _seed_snapshot(db, snap_date=d(-7), close_price=1500)
    _seed_snapshot(db, snap_date=d(-5), close_price=1800)
    resp = _post_transfer(client, kind="reprice")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert float(body["used_price"]) == pytest.approx(1800)
    assert str(body["used_price_date"]) == d(-5).isoformat()
    _assert_holding(db, 40, 1800, account_type="NISA", broker=BROKER_TO)


def test_reprice_without_any_snapshot_is_422(client, db):
    _seed_from_holding(db)
    resp = _post_transfer(client, kind="reprice")
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)
    assert _holding(db, account_type="NISA", broker=BROKER_TO) is None


def test_reprice_skips_null_close_snapshot_and_uses_older(client, db):
    # 直近行の終値が NULL の場合は飛ばし、それより古い終値のある行を使う。
    _seed_from_holding(db)
    _seed_snapshot(db, snap_date=d(-10), close_price=1200)
    _seed_snapshot(db, snap_date=d(-6), close_price=None)
    resp = _post_transfer(client, kind="reprice")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert float(body["used_price"]) == pytest.approx(1200)
    assert str(body["used_price_date"]) == d(-10).isoformat()
    _assert_holding(db, 60, 900, account_type="特定", broker=BROKER_FROM)
    _assert_holding(db, 40, 1200, account_type="NISA", broker=BROKER_TO)


def test_reprice_with_only_null_close_snapshots_is_422(client, db):
    # 終値のある行が1件も無ければ、スナップショットなしと同じく 422。
    _seed_from_holding(db)
    _seed_snapshot(db, snap_date=d(-7), close_price=None)
    _seed_snapshot(db, snap_date=d(-6), close_price=None)
    resp = _post_transfer(client, kind="reprice")
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)
    assert _holding(db, account_type="NISA", broker=BROKER_TO) is None


def test_reprice_same_key_and_insufficient_are_422(client, db):
    _seed_from_holding(db, shares=30)
    _seed_snapshot(db, snap_date=d(-7), close_price=1500)
    resp = _post_transfer(
        client, kind="reprice",
        to_account_type="特定", to_broker=BROKER_FROM)
    assert resp.status_code == 422, resp.text
    resp = _post_transfer(client, kind="reprice", shares=40)
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 30, 900, account_type="特定", broker=BROKER_FROM)


# ---------------------------------------------------------------- 銘柄変更


def _seed_code_change(client_db, shares=100, avg_price=900):
    _seed_stock(client_db, code="8888", name="新テスト銘柄")
    _seed_from_holding(client_db, shares=shares, avg_price=avg_price)


def test_code_change_carries_total_amount_to_new_key(client, db):
    _seed_code_change(db)
    resp = _post_code_change(client)
    assert resp.status_code == 201, resp.text
    # 元キーの保有は終了する。
    assert _holding(db, account_type="特定", broker=BROKER_FROM) is None
    # 総額 100株@900 = 90000 を割当50株で引き継ぐ: 50株@1800。
    _assert_holding(db, 50, 1800, code="8888",
                    account_type="特定", broker=BROKER_FROM)

    rows = _transfer_events(db, code="9999") + _transfer_events(db, code="8888")
    assert len(rows) == 2, f"対の2イベントが記録されていません: {rows!r}"
    for event in rows:
        assert event["source_type"] == "code_change"
        assert event["event_date"] == d(-5)
    assert rows[0]["event_group_id"]
    assert rows[0]["event_group_id"] == rows[1]["event_group_id"]
    from_event = next(e for e in rows if e["code"] == "9999")
    assert from_event["delta_shares"] == -100
    assert from_event["shares_before"] == 100
    assert from_event["shares_after"] == 0
    assert float(from_event["avg_price_before"]) == pytest.approx(900)
    to_event = next(e for e in rows if e["code"] == "8888")
    assert to_event["delta_shares"] == 50
    assert to_event["shares_before"] == 0
    assert to_event["shares_after"] == 50
    assert float(to_event["avg_price_after"]) == pytest.approx(1800)
    assert float(to_event["price"]) == pytest.approx(1800)


def test_code_change_keeps_master_name_for_new_code(client, db):
    _seed_code_change(db)
    resp = _post_code_change(client)
    assert resp.status_code == 201, resp.text
    row = db.execute(
        "SELECT * FROM stocks WHERE code = '8888'").fetchone()
    assert row is not None
    assert row["name"] == "新テスト銘柄"


def test_code_change_resolves_unknown_new_code(client, db,
                                                         monkeypatch):
    _seed_from_holding(db)

    async def fake_fetch(code, **kwargs):
        return ("東証", "取得銘柄", 1000, {})

    monkeypatch.setattr(stock_resolve, "resolve_stock_info", fake_fetch)
    resp = _post_code_change(client, new_code="7777")
    assert resp.status_code == 201, resp.text
    row = db.execute(
        "SELECT * FROM stocks WHERE code = '7777'").fetchone()
    assert row is not None
    assert row["name"] == "取得銘柄"
    _assert_holding(db, 50, 1800, code="7777",
                    account_type="特定", broker=BROKER_FROM)


def test_code_change_resolution_failure_is_502_and_registers_nothing(
        client, db, monkeypatch):
    _seed_from_holding(db)

    async def failing_fetch(code, **kwargs):
        raise RuntimeError("not found")

    monkeypatch.setattr(stock_resolve, "resolve_stock_info", failing_fetch)
    resp = _post_code_change(client, new_code="7777")
    assert resp.status_code == 502, resp.text
    assert _transfer_events(db, code="9999") == []
    assert db.execute(
        "SELECT * FROM stocks WHERE code = '7777'").fetchone() is None
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)


def test_code_change_same_code_is_422(client, db):
    _seed_code_change(db)
    resp = _post_code_change(client, new_code="9999")
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)


def test_code_change_without_holding_is_422(client, db):
    _seed_stock(db, code="8888", name="新テスト銘柄")
    _seed_stock(db)
    _seed_broker(db, BROKER_FROM)
    resp = _post_code_change(client)
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    assert _transfer_events(db, code="8888") == []


@pytest.mark.parametrize("allocated", [0, -10])
def test_code_change_allocated_shares_must_be_positive(client, db, allocated):
    _seed_code_change(db)
    resp = _post_code_change(client, allocated_shares=allocated)
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)


# ------------------------------------------------- 銘柄変更の全キー一括（#257）


def _seed_multi_key_code_change(db):
    _seed_stock(db, code="8888", name="新テスト銘柄")
    _seed_stock(db)
    _seed_broker(db, BROKER_FROM)
    _seed_broker(db, BROKER_TO)
    _seed_holding(db, account_type="特定", broker=BROKER_FROM,
                  avg_price=900, shares=100)
    _seed_holding(db, account_type="NISA", broker=BROKER_TO,
                  avg_price=600, shares=50)
    _seed_holding(db, account_type="普通", broker=BROKER_FROM,
                  avg_price=300, shares=50)


def test_code_change_moves_all_keys_proportionally(client, db):
    _seed_multi_key_code_change(db)
    # 旧合計200株へ合計100株を割り当て: 100→50、50→25、50→25。
    resp = _post_code_change(client, allocated_shares=100)
    assert resp.status_code == 201, resp.text
    for account_type, broker in (("特定", BROKER_FROM),
                                 ("NISA", BROKER_TO),
                                 ("普通", BROKER_FROM)):
        assert _holding(db, account_type=account_type,
                        broker=broker) is None
    # 取得金額はキーごとに引き継ぐ: 90000/50、30000/25、15000/25。
    _assert_holding(db, 50, 1800, code="8888",
                    account_type="特定", broker=BROKER_FROM)
    _assert_holding(db, 25, 1200, code="8888",
                    account_type="NISA", broker=BROKER_TO)
    _assert_holding(db, 25, 600, code="8888",
                    account_type="普通", broker=BROKER_FROM)

    rows = (_transfer_events(db, code="9999")
            + _transfer_events(db, code="8888"))
    assert len(rows) == 6, f"全キー分の6イベントがありません: {rows!r}"
    assert all(e["source_type"] == "code_change" for e in rows)
    assert len({e["event_group_id"] for e in rows}) == 1
    assert rows[0]["event_group_id"]
    allocated = {
        (e["account_type"], e["broker"]): e["delta_shares"]
        for e in rows if e["code"] == "8888"}
    assert allocated == {("特定", BROKER_FROM): 50,
                         ("NISA", BROKER_TO): 25,
                         ("普通", BROKER_FROM): 25}
    # 一覧では1行に畳まれ、合計であることが分かる。
    listed = [r for r in _list_rows(db)
              if r.get("source_type") == "code_change"]
    assert len(listed) == 1, f"1行に畳まれていません: {listed!r}"
    assert listed[0]["allocated_shares"] == 100
    assert listed[0]["shares"] == 200
    assert "9999 → 8888" in listed[0]["detail"]
    assert "全口座・全証券会社" in listed[0]["detail"]
    assert "100株" in listed[0]["detail"]
    assert listed[0]["account_type"] == "全口座・全証券会社"
    assert listed[0]["broker"] is None


def test_code_change_fractional_allocation_is_422_and_records_nothing(
        client, db):
    _seed_stock(db, code="8888", name="新テスト銘柄")
    _seed_stock(db)
    _seed_broker(db, BROKER_FROM)
    _seed_broker(db, BROKER_TO)
    _seed_holding(db, account_type="特定", broker=BROKER_FROM,
                  avg_price=900, shares=100)
    _seed_holding(db, account_type="NISA", broker=BROKER_TO,
                  avg_price=600, shares=50)
    # 旧合計150株へ100株: 100株のキーは 66.66…株で端数が出る。
    resp = _post_code_change(client, allocated_shares=100)
    assert resp.status_code == 422, resp.text
    assert "端数" in resp.json()["detail"]
    # 開始基点も含め、何も記録しない。
    assert _events(db, code="9999") == []
    assert _events(db, code="8888") == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)
    _assert_holding(db, 50, 600, account_type="NISA", broker=BROKER_TO)


def test_code_change_ignores_account_type_and_broker(client, db):
    # 送られても無視する: 保有は特定×テスト証券だけだが、別の
    # 口座・証券会社を指定してもそのキーが移る。
    _seed_code_change(db)
    resp = _post_code_change(client, account_type="NISA",
                             broker=BROKER_TO)
    assert resp.status_code == 201, resp.text
    assert _holding(db, account_type="特定", broker=BROKER_FROM) is None
    _assert_holding(db, 50, 1800, code="8888",
                    account_type="特定", broker=BROKER_FROM)
    assert _holding(db, code="8888", account_type="NISA",
                    broker=BROKER_TO) is None


def test_code_change_account_type_outside_allowlist_is_422(client, db):
    # 無視するのは値の意味で、スキーマの許可リスト検証は従来どおり。
    _seed_code_change(db)
    resp = _post_code_change(client, account_type="一般")
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)


def _seed_baseline_event(db, account_type, broker, shares, avg_price,
                         event_date):
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, abs_shares, abs_avg_price)"
        " VALUES ('9999', %s, %s, 'baseline', 'manual', %s, %s, %s)",
        (account_type, broker, event_date, shares, avg_price),
    )
    db.commit()


def test_code_change_includes_event_derived_keys_and_skips_empty(
        client, db):
    _seed_stock(db, code="8888", name="新テスト銘柄")
    _seed_stock(db)
    _seed_broker(db, BROKER_FROM)
    _seed_broker(db, BROKER_TO)
    # 保有行のみのキー。
    _seed_holding(db, account_type="特定", broker=BROKER_FROM,
                  avg_price=900, shares=100)
    # イベント列だけのキー（保有行なし、導出では50株）。
    _seed_baseline_event(db, "NISA", BROKER_TO, 50, 600, d(-10))
    # 直前に保有が無いキー（基点の後に全株売却済み）は対象外。
    _seed_baseline_event(db, "普通", BROKER_FROM, 30, 100, d(-10))
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, delta_shares, price)"
        " VALUES ('9999', '普通', %s, 'sell', 'manual', %s, -30, 100)",
        (BROKER_FROM, d(-9)),
    )
    db.commit()
    # 対象は100株と50株の2キー。合計150株へ75株: 50株と25株。
    resp = _post_code_change(client, allocated_shares=75)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 50, 1800, code="8888",
                    account_type="特定", broker=BROKER_FROM)
    _assert_holding(db, 25, 1200, code="8888",
                    account_type="NISA", broker=BROKER_TO)
    rows = (_transfer_events(db, code="9999")
            + _transfer_events(db, code="8888"))
    assert len(rows) == 4, f"対象2キー分の4イベントがありません: {rows!r}"
    assert all(e["account_type"] != "普通" for e in rows)


def test_code_change_holding_only_after_event_date_is_422(client, db):
    # 保有が効力発生日より後に始まる場合は、直前の保有が無い。
    _seed_stock(db, code="8888", name="新テスト銘柄")
    _seed_stock(db)
    _seed_broker(db, BROKER_FROM)
    _seed_baseline_event(db, "特定", BROKER_FROM, 100, 900, d(-1))
    resp = _post_code_change(client)  # 効力発生日は d(-5)
    assert resp.status_code == 422, resp.text
    assert _transfer_events(db) == []
    assert _transfer_events(db, code="8888") == []


def test_code_change_mixes_into_existing_destination_holding(client, db):
    _seed_code_change(db)
    _seed_holding(db, code="8888", account_type="特定",
                  broker=BROKER_FROM, avg_price=500, shares=10)
    resp = _post_code_change(client)
    assert resp.status_code == 201, resp.text
    # (10株@500 + 割当50株で総額90000) / 60株 = 1583.33…。
    _assert_holding(db, 60, 95000 / 60, code="8888",
                    account_type="特定", broker=BROKER_FROM)


def test_delete_code_change_group_restores_all_keys(client, db):
    _seed_multi_key_code_change(db)
    resp = _post_code_change(client, allocated_shares=100)
    assert resp.status_code == 201, resp.text
    rows = (_transfer_events(db, code="9999")
            + _transfer_events(db, code="8888"))
    to_event = next(e for e in rows if e["code"] == "8888")
    preview = client.post(
        f"/api/v1/stock-events/{to_event['id']}/delete-preview")
    assert preview.status_code == 200, preview.text
    assert BROKER_FROM in preview.text
    assert BROKER_TO in preview.text
    resp = client.delete(f"/api/v1/stock-events/{to_event['id']}")
    assert resp.status_code == 204, resp.text
    for event in rows:
        row = db.execute(
            "SELECT * FROM holding_events WHERE id = %s", (event["id"],)
        ).fetchone()
        assert row["voided_at"] is not None
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)
    _assert_holding(db, 50, 600, account_type="NISA", broker=BROKER_TO)
    _assert_holding(db, 50, 300, account_type="普通", broker=BROKER_FROM)
    for account_type, broker in (("特定", BROKER_FROM),
                                 ("NISA", BROKER_TO),
                                 ("普通", BROKER_FROM)):
        assert _holding(db, code="8888", account_type=account_type,
                        broker=broker) is None


def test_code_change_form_has_no_account_or_broker_fields(client, db):
    seed_settings(db)
    _seed_from_holding(db)
    page = client.get("/orders-and-stock-events").text
    # 割り当て株数は合計であることが分かるラベルと説明。
    assert "割り当てられた株数（全口座・全証券会社の合計）" in page
    assert "全口座・全証券会社の保有を一括" in page
    # 銘柄変更では口座・証券会社の欄（単一キー欄）を出さない。
    assert ("'se-single-key-fields': kind === 'ratio'"
            " || kind === 'other_acquisition'") in page
    # 送信ペイロードにも口座・証券会社を含めない。
    start = page.index("} else if (kind === 'code_change') {")
    end = page.index("} else if (kind === 'other_acquisition') {", start)
    segment = page[start:end]
    assert "account_type" not in segment
    assert "broker" not in segment


# ------------------------------------------------------------------- 一覧


def _list_rows(db):
    return [dict(r) if not isinstance(r, dict) else r
            for r in services.list_stock_events(db)]


def test_service_list_folds_transfer_pair_into_one_row(client, db):
    _setup_transfer(client, db)
    rows = [r for r in _list_rows(db) if r.get("kind") == "transfer"]
    assert len(rows) == 1, f"対が1行にまとまっていません: {rows!r}"
    row = rows[0]
    assert row.get("source_type") == "transfer"
    text = repr(row)
    # 内容の材料: 元キーと先キー、株数が行から分かる。
    assert BROKER_FROM in text
    assert BROKER_TO in text
    assert "40" in text


def _stock_events_panel(page):
    idx = page.index('id="panel-stock-events"')
    return page[idx:]


def test_history_page_renders_transfer_row(client, db):
    seed_settings(db)
    _setup_transfer(client, db)
    page = client.get("/orders-and-stock-events").text
    panel = _stock_events_panel(page)
    assert "移管" in panel
    assert "→" in panel, "内容に元キー → 先キーが含まれません"
    assert BROKER_FROM in panel
    assert BROKER_TO in panel
    assert "40" in panel
    # 空状態注記はその場更新のため常設するが、行があるときは
    # hidden で表示されない（#832）。
    assert 'id="stock-events-none-note" hidden' in panel


def test_history_page_renders_reprice_row(client, db):
    seed_settings(db)
    _seed_from_holding(db)
    _seed_snapshot(db, snap_date=d(-7), close_price=1500)
    resp = _post_transfer(client, kind="reprice")
    assert resp.status_code == 201, resp.text
    page = client.get("/orders-and-stock-events").text
    panel = _stock_events_panel(page)
    assert "単価付け替え" in panel
    assert "→" in panel
    assert "1500" in panel, "内容に付け替え単価が含まれません"
    assert "40" in panel


def test_history_page_renders_code_change_row(client, db):
    seed_settings(db)
    _seed_code_change(db)
    resp = _post_code_change(client)
    assert resp.status_code == 201, resp.text
    page = client.get("/orders-and-stock-events").text
    panel = _stock_events_panel(page)
    assert "銘柄変更" in panel
    assert "9999" in panel
    assert "8888" in panel, "内容に新コードが含まれません"
    assert "→" in panel
    assert "50" in panel


# ------------------------------------------------------------------- 削除


def test_delete_preview_and_delete_void_both_sides_of_transfer(client, db):
    pair = _setup_transfer(client, db)
    to_event = next(e for e in pair if e["delta_shares"] == 40)

    # 片側（先側）の id でプレビューしても両キーの影響が入る。
    resp = client.post(
        f"/api/v1/stock-events/{to_event['id']}/delete-preview")
    assert resp.status_code == 200, resp.text
    text = resp.text
    assert BROKER_FROM in text
    assert BROKER_TO in text
    numbers = _numbers(resp.json())
    for expected in (100, 60, 40, 0, 900):
        assert any(abs(n - expected) < 1e-6 for n in numbers), (
            f"プレビューに {expected} が含まれません: {text}"
        )
    # プレビューは状態を変えない。
    _assert_holding(db, 60, 900, account_type="特定", broker=BROKER_FROM)
    _assert_holding(db, 40, 900, account_type="NISA", broker=BROKER_TO)

    resp = client.delete(f"/api/v1/stock-events/{to_event['id']}")
    assert resp.status_code == 204, resp.text
    # 両側同時に void され、両キーが移管前の状態に戻る。
    for event in pair:
        row = db.execute(
            "SELECT * FROM holding_events WHERE id = %s", (event["id"],)
        ).fetchone()
        assert row["voided_at"] is not None
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)
    assert _holding(db, account_type="NISA", broker=BROKER_TO) is None


def test_delete_code_change_pair_restores_original_key(client, db):
    _seed_code_change(db)
    resp = _post_code_change(client)
    assert resp.status_code == 201, resp.text
    rows = _transfer_events(db, code="9999") + _transfer_events(db, code="8888")
    from_event = next(e for e in rows if e["code"] == "9999")
    resp = client.delete(f"/api/v1/stock-events/{from_event['id']}")
    assert resp.status_code == 204, resp.text
    for event in rows:
        row = db.execute(
            "SELECT * FROM holding_events WHERE id = %s", (event["id"],)
        ).fetchone()
        assert row["voided_at"] is not None
    _assert_holding(db, 100, 900, account_type="特定", broker=BROKER_FROM)
    assert _holding(db, code="8888", account_type="特定",
                    broker=BROKER_FROM) is None
