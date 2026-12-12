"""Issue #129 分割PR 129d: 基点より前の取引の選択フロー。

仕様書（lifecycle-spec-consolidated）§3.5（ケース2-4 の選択フローに
一本化）・§2.1・§2.3 と 129d の分割仕様が定める契約を、実装に
先立って失敗するテストで固定する。対象は API（web/app/main.py の
POST /api/v1/buys・POST /api/v1/sales・POST /api/v1/buys/{id}/
executions・POST /api/v1/sales/{id}/executions。振る舞いは
サービス層が担い、API はその結果を返す）と履歴画面（/orders-and-stock-events）:

1. 口座区分を指定した取引の登録（買い・売り）と約定の追加で、
   その取引の発生日（約定日）以降に、そのキー（銘柄×口座区分×
   証券会社）の基点イベントが存在する場合（発生日と同日の基点も
   含む）、通常登録せず「選択が必要」として 409 を返す。応答には
   baseline_date（発生日以降で最初の基点の日付）、baseline_shares
   （一覧時点の株数＝その基点の最新の訂正を適用した絶対値の株数）、
   shares_if_included（この取引を反映した場合の現在の株数）、
   shares_if_not_included（反映しない場合の現在の株数）を含める。
   この時点では取引レコードもイベントも作られない。
2. 利用者の選択は再送リクエストに baseline_included（true/false）
   を付けて表す。true（基点に含まれている）は通常どおり登録し、
   導出では基点に覆われて現在の保有に効かない。false（基点に
   含まれていない）は差分イベントに not_in_baseline の印を付けて
   登録し、導出では基点の後ろに効かせる（現在の保有に反映）。
3. 開始基点より前の取引もこの選択フローの対象とし、エラーには
   しない（開始基点＝そのキーの最初の基点イベントより前の取引も
   409 の選択フローに入る）。
4. 基点が存在しないキー、発生日より前にしか基点がないキー、
   別のキーの基点しかない場合、口座区分なしの登録は、従来どおり
   選択なしで登録できる（ガードとして固定する）。
5. 画面: 売買の登録と約定追加の送信で 409（選択が必要）が
   返ったら、数字（一覧時点の株数、反映した場合／しない場合の
   現在の株数）を示すダイアログ（DESIGN.md 第6節の部品）を出し、
   利用者に選ばせて baseline_included 付きで再送する。文言の
   細部は固定せず、ダイアログの存在と数字の表示・再送の仕組み
   （409 の判別と baseline_included の送信）を固定する。

基点のあるキーは、インポート（#131 の範囲で未実装）に頼らず、
テスト内で基点イベントを holding_events に直接置いて作る。
導出側の not_in_baseline の効き方（基点の後ろに効く・次の基点に
吸収される）は web/app/derivation.py に実装済みで、ここでは
登録経路がその導出とつながることだけを固定する。

サービス層の新しい関数の名前・引数は分割仕様で指定されていない
ため、129b と同様に契約は API の形で固定する（API の振る舞いは
サービス層の振る舞いそのものである）。

Red の確認（想定）: 現行実装に選択フローが無いため、基点より前の
登録・約定追加は 409 にならず（買いは 201 で吸収されたまま登録
され、売りは発生時点のカバー判定で 422 になる）、
baseline_included を付けた再送でも印が付かず、画面には選択
ダイアログと再送の仕組みが無いことで失敗する想定。ガードテスト
（基点なし・前の基点のみ・別キー・口座区分なし・基点より後の
約定追加）は現行でも合格し、実装後の回帰防止として残す。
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
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (name,))
    db.commit()


def _seed_baseline(db, code="9999", account_type="特定", broker=None,
                   on=None, shares=100, avg_price=800):
    """基点イベントを直接置き、holdings 行をその値にそろえる。

    インポート（#131）は未実装のため、基点のあるキーはこの形で
    作る。戻り値は基点イベントの id（訂正を付けるテスト用）。
    """
    row = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, abs_shares, abs_avg_price, event_date)"
        " VALUES (%s,%s,%s,'baseline','manual',NULL,%s,%s,%s)"
        " RETURNING id",
        (code, account_type, broker, shares, avg_price, on),
    ).fetchone()
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s,%s,%s,%s,%s)"
        " ON CONFLICT DO NOTHING",
        (code, account_type, broker, avg_price, shares),
    )
    db.commit()
    return row["id"]


def _seed_baseline_correction(db, baseline_id, code="9999",
                              account_type="特定", broker=None,
                              shares=120, avg_price=800):
    """基点への最新の訂正（baseline_correction）を直接置く。"""
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, abs_shares, abs_avg_price,"
        " corrects_event_id, event_date)"
        " VALUES (%s,%s,%s,'baseline_correction','manual',NULL,%s,%s,"
        "%s,NULL)",
        (code, account_type, broker, shares, avg_price, baseline_id),
    )
    # holdings 行は訂正を適用した値が正。
    db.execute(
        "UPDATE holdings SET shares = %s, avg_price = %s"
        " WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (shares, avg_price, code, account_type, broker),
    )
    db.commit()


def _events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id",
        (code,),
    ).fetchall()


def _delta_events(db, code="9999"):
    return [ev for ev in _events(db, code)
            if ev["kind"] in ("buy", "sell")]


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
        "shares": 30,
        "executed_shares": 30,
        "executed_date": d(-20).isoformat(),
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
        "sell_shares": 30,
        "executed_shares": 30,
        "executed_date": d(-20).isoformat(),
        "status": "自動",
        "account_type": "特定",
    }
    payload.update(over)
    return payload


def _choice_fields(response):
    """409 応答から選択用の数字を取り出す。

    応答の形（トップレベルか detail の中か）は実装の選択に委ね、
    どちらの階層にあっても同じキーで読めることだけを固定する。
    """
    body = response.json()
    merged = {}
    if isinstance(body, dict):
        merged.update(body)
        detail = body.get("detail")
        if isinstance(detail, dict):
            merged.update(detail)
    return merged


def _assert_choice(response, *, baseline_date, baseline_shares,
                   shares_if_included, shares_if_not_included):
    assert response.status_code == 409, response.text
    fields = _choice_fields(response)
    assert fields.get("baseline_date") == baseline_date.isoformat()
    assert fields.get("baseline_shares") == baseline_shares
    assert fields.get("shares_if_included") == shares_if_included
    assert fields.get("shares_if_not_included") == shares_if_not_included


# ------------------------------------------------------- 買い: 選択が必要


def test_api_buy_before_baseline_requires_choice_and_posts_nothing(
        client, db):
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post("/api/v1/buys", json=_buy_payload())
    # 一覧時点 100株。反映すれば（基点に含まれていれば）現在は
    # 100株のまま、反映しなければ基点の後ろに効いて 130株。
    _assert_choice(r, baseline_date=d(-10), baseline_shares=100,
                   shares_if_included=100, shares_if_not_included=130)
    # 選択が必要な時点では取引レコードもイベントも作られない。
    assert client.get("/api/v1/buys").json() == []
    assert _delta_events(db) == []
    assert len(_events(db)) == 1  # 基点だけ
    assert _holding(db)["shares"] == 100


def test_api_buy_on_baseline_day_requires_choice(client, db):
    # 発生日と同日の基点も選択フローの対象（同日の売買は基点に
    # 含まれる側として扱う前提のため）。
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post(
        "/api/v1/buys",
        json=_buy_payload(executed_date=d(-10).isoformat()))
    _assert_choice(r, baseline_date=d(-10), baseline_shares=100,
                   shares_if_included=100, shares_if_not_included=130)
    assert client.get("/api/v1/buys").json() == []
    assert _delta_events(db) == []


def test_api_buy_before_starting_baseline_requires_choice(client, db):
    # 開始基点（そのキーの最初のイベントである基点）より前の取引も
    # エラーにせず選択フローの対象とする。
    _seed_stock(db)
    _seed_baseline(db, on=d(-3), shares=50, avg_price=900)
    r = client.post(
        "/api/v1/buys",
        json=_buy_payload(executed_date=d(-30).isoformat()))
    _assert_choice(r, baseline_date=d(-3), baseline_shares=50,
                   shares_if_included=50, shares_if_not_included=80)
    assert _delta_events(db) == []


def test_api_buy_choice_uses_first_baseline_on_or_after_date(client, db):
    # 基点が複数ある場合、baseline_date は発生日以降で最初の基点。
    # 「含まれていない」差分はその最初の基点の後ろに効くが、
    # 次の基点に吸収されるため、現在の株数はどちらも 90株になる
    # （導出の defer 先は最初の基点であることの固定）。
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, abs_shares, abs_avg_price, event_date)"
        " VALUES ('9999','特定',NULL,'baseline','manual',NULL,90,900,"
        "%s)",
        (d(-5),),
    )
    db.execute(
        "UPDATE holdings SET shares = 90, avg_price = 900"
        " WHERE code = '9999' AND account_type = '特定'"
        " AND broker IS NULL")
    db.commit()
    r = client.post("/api/v1/buys", json=_buy_payload())
    _assert_choice(r, baseline_date=d(-10), baseline_shares=100,
                   shares_if_included=90, shares_if_not_included=90)
    r = client.post("/api/v1/buys",
                    json=_buy_payload(baseline_included=False))
    assert r.status_code == 201, r.text
    events = _delta_events(db)
    assert len(events) == 1
    assert events[0]["not_in_baseline"]
    # 次の基点が正なので現在の保有は 90株のまま。
    assert _holding(db)["shares"] == 90


def test_api_buy_choice_baseline_shares_use_latest_correction(client, db):
    # baseline_shares は基点の最新の訂正を適用した絶対値。
    _seed_stock(db)
    baseline_id = _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    _seed_baseline_correction(db, baseline_id, shares=120, avg_price=800)
    assert _holding(db)["shares"] == 120
    r = client.post("/api/v1/buys", json=_buy_payload())
    _assert_choice(r, baseline_date=d(-10), baseline_shares=120,
                   shares_if_included=120, shares_if_not_included=150)


def test_api_buy_choice_scoped_to_key_broker(client, db):
    # キーは証券会社まで含む: 同じ銘柄・口座でも証券会社が違えば
    # そのキーの基点で判定する。
    _seed_stock(db)
    _seed_broker(db)
    _seed_baseline(db, broker=BROKER, on=d(-10), shares=100,
                   avg_price=800)
    r = client.post("/api/v1/buys", json=_buy_payload(broker=BROKER))
    _assert_choice(r, baseline_date=d(-10), baseline_shares=100,
                   shares_if_included=100, shares_if_not_included=130)


# ------------------------------------------------------- 買い: 再送の結果


def test_api_buy_resend_included_registers_and_is_absorbed(client, db):
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post("/api/v1/buys",
                    json=_buy_payload(baseline_included=True))
    assert r.status_code == 201, r.text
    events = _delta_events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "buy"
    assert ev["event_date"] == d(-20)
    assert ev["delta_shares"] == 30
    assert not ev["not_in_baseline"]
    # 基点に覆われ、現在の保有には効かない。
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == 800.0


def test_api_buy_resend_not_included_marks_and_applies_after_baseline(
        client, db):
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post("/api/v1/buys",
                    json=_buy_payload(baseline_included=False))
    assert r.status_code == 201, r.text
    events = _delta_events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "buy"
    assert ev["event_date"] == d(-20)
    assert ev["delta_shares"] == 30
    assert ev["not_in_baseline"]
    # 導出では基点の後ろに効く: 100株@800 に 30株@1000 が混ざる。
    holding = _holding(db)
    assert holding["shares"] == 130
    assert float(holding["avg_price"]) == pytest.approx(
        (100 * 800 + 30 * 1000) / 130)


# ------------------------------------------------------- 売り: 選択フロー


def test_api_sale_before_baseline_requires_choice_and_posts_nothing(
        client, db):
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post("/api/v1/sales", json=_sale_payload())
    # 反映しなければ基点の後ろで 30株減って 70株。
    _assert_choice(r, baseline_date=d(-10), baseline_shares=100,
                   shares_if_included=100, shares_if_not_included=70)
    assert client.get("/api/v1/sales").json() == []
    assert _delta_events(db) == []
    assert _holding(db)["shares"] == 100


def test_api_sale_resend_included_registers_and_is_absorbed(client, db):
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post("/api/v1/sales",
                    json=_sale_payload(baseline_included=True))
    assert r.status_code == 201, r.text
    events = _delta_events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "sell"
    assert ev["event_date"] == d(-20)
    assert ev["delta_shares"] == -30
    assert not ev["not_in_baseline"]
    assert _holding(db)["shares"] == 100


def test_api_sale_resend_not_included_marks_and_applies_after_baseline(
        client, db):
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post("/api/v1/sales",
                    json=_sale_payload(baseline_included=False))
    assert r.status_code == 201, r.text
    events = _delta_events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "sell"
    assert ev["delta_shares"] == -30
    assert ev["not_in_baseline"]
    holding = _holding(db)
    assert holding["shares"] == 70
    assert float(holding["avg_price"]) == 800.0



def test_api_sale_resend_not_included_exceeding_baseline_is_refused(
        client, db):
    # 要対応-1 回帰: 「含まれていない」売りは基点の後ろに効くため、
    # 基点の株数を超える売りはカバー判定で 422 にする（従来は免除
    # されて登録が通り、導出がマイナス株数になっていた）。
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=40, avg_price=800)
    payload = _sale_payload(sell_shares=80, executed_shares=80)
    r = client.post("/api/v1/sales", json=payload)
    _assert_choice(r, baseline_date=d(-10), baseline_shares=40,
                   shares_if_included=40, shares_if_not_included=-40)
    r = client.post(
        "/api/v1/sales",
        json=_sale_payload(sell_shares=80, executed_shares=80,
                           baseline_included=False))
    assert r.status_code == 422, r.text
    assert client.get("/api/v1/sales").json() == []
    assert _delta_events(db) == []
    assert _holding(db)["shares"] == 40


def test_api_sale_resend_included_exceeding_baseline_is_absorbed(
        client, db):
    # 「含まれている」売りは基点に吸収されるため、基点の株数を
    # 超えても従来どおり免除され登録できる。
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=40, avg_price=800)
    r = client.post(
        "/api/v1/sales",
        json=_sale_payload(sell_shares=80, executed_shares=80,
                           baseline_included=True))
    assert r.status_code == 201, r.text
    assert _holding(db)["shares"] == 40

# ------------------------------------------------------- 約定追加: 選択フロー


def _buy_order(client, **over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "avg_price": 1000,
        "shares": 100,
        "executed_shares": 0,
        "executed_date": None,
        "status": "注文中",
        "account_type": "特定",
    }
    payload.update(over)
    r = client.post("/api/v1/buys", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _sale_order(client, **over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "buy_price": 800,
        "sell_price": 1200,
        "sell_shares": 100,
        "executed_shares": 0,
        "executed_date": None,
        "status": "自動",
        "account_type": "特定",
    }
    payload.update(over)
    r = client.post("/api/v1/sales", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _execution_payload(**over):
    payload = {
        "executed_date": d(-20).isoformat(),
        "executed_shares": 30,
        "price": 1000,
    }
    payload.update(over)
    return payload


def test_api_buy_execution_before_baseline_requires_choice(client, db):
    _seed_stock(db)
    lot = _buy_order(client)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post(f"/api/v1/buys/{lot['id']}/executions",
                    json=_execution_payload())
    _assert_choice(r, baseline_date=d(-10), baseline_shares=100,
                   shares_if_included=100, shares_if_not_included=130)
    # 選択が必要な時点では約定もイベントも記録されない。
    assert _delta_events(db) == []
    row = client.get("/api/v1/buys").json()[0]
    assert row["executed_shares"] == 0
    assert _holding(db)["shares"] == 100


def test_api_buy_execution_resend_not_included_marks_event(client, db):
    _seed_stock(db)
    lot = _buy_order(client)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post(
        f"/api/v1/buys/{lot['id']}/executions",
        json=_execution_payload(baseline_included=False))
    assert r.status_code == 200, r.text
    assert r.json()["executed_shares"] == 30
    events = _delta_events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "buy"
    assert ev["source_type"] == "buy_lot"
    assert ev["source_id"] == lot["id"]
    assert ev["event_date"] == d(-20)
    assert ev["not_in_baseline"]
    assert _holding(db)["shares"] == 130


def test_api_buy_execution_resend_included_is_absorbed(client, db):
    _seed_stock(db)
    lot = _buy_order(client)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post(
        f"/api/v1/buys/{lot['id']}/executions",
        json=_execution_payload(baseline_included=True))
    assert r.status_code == 200, r.text
    assert r.json()["executed_shares"] == 30
    events = _delta_events(db)
    assert len(events) == 1
    assert not events[0]["not_in_baseline"]
    assert _holding(db)["shares"] == 100


def test_api_sale_execution_before_baseline_choice_and_resend(client, db):
    _seed_stock(db)
    sale = _sale_order(client)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    payload = _execution_payload(price=1200)
    r = client.post(f"/api/v1/sales/{sale['id']}/executions",
                    json=payload)
    _assert_choice(r, baseline_date=d(-10), baseline_shares=100,
                   shares_if_included=100, shares_if_not_included=70)
    assert _delta_events(db) == []
    assert client.get("/api/v1/sales").json()[0]["executed_shares"] == 0

    r = client.post(
        f"/api/v1/sales/{sale['id']}/executions",
        json=_execution_payload(price=1200, baseline_included=False))
    assert r.status_code == 200, r.text
    assert r.json()["executed_shares"] == 30
    events = _delta_events(db)
    assert len(events) == 1
    ev = events[0]
    assert ev["kind"] == "sell"
    assert ev["source_type"] == "sale"
    assert ev["source_id"] == sale["id"]
    assert ev["delta_shares"] == -30
    assert ev["not_in_baseline"]
    assert _holding(db)["shares"] == 70



def test_api_sale_execution_resend_not_included_exceeding_baseline_is_refused(
        client, db):
    # 要対応-1 回帰（約定追加）: 基点の株数を超える売り約定の
    # 「含まれていない」再送もカバー判定で 422 にする。
    _seed_stock(db)
    sale = _sale_order(client)
    _seed_baseline(db, on=d(-10), shares=40, avg_price=800)
    r = client.post(
        f"/api/v1/sales/{sale['id']}/executions",
        json=_execution_payload(price=1200, executed_shares=80,
                                baseline_included=False))
    assert r.status_code == 422, r.text
    assert _delta_events(db) == []
    assert client.get("/api/v1/sales").json()[0]["executed_shares"] == 0
    assert _holding(db)["shares"] == 40

# ------------------------------------------------------- ガード（従来どおり）


def test_api_buy_without_baseline_registers_without_choice(client, db):
    _seed_stock(db)
    r = client.post("/api/v1/buys", json=_buy_payload())
    assert r.status_code == 201, r.text
    assert _holding(db)["shares"] == 30
    events = _delta_events(db)
    assert len(events) == 1
    assert not events[0]["not_in_baseline"]


def test_api_buy_with_only_earlier_baseline_registers_without_choice(
        client, db):
    # 発生日より前にしか基点がないキーは選択なしで登録できる。
    _seed_stock(db)
    _seed_baseline(db, on=d(-30), shares=100, avg_price=800)
    r = client.post("/api/v1/buys", json=_buy_payload())
    assert r.status_code == 201, r.text
    assert _holding(db)["shares"] == 130
    events = _delta_events(db)
    assert len(events) == 1
    assert not events[0]["not_in_baseline"]


def test_api_buy_baseline_of_other_key_does_not_require_choice(
        client, db):
    # 別のキー（口座区分違い）の基点はこのキーの判定に使わない。
    _seed_stock(db)
    _seed_baseline(db, account_type="NISA", on=d(-10), shares=100,
                   avg_price=800)
    r = client.post("/api/v1/buys", json=_buy_payload())
    assert r.status_code == 201, r.text
    assert _holding(db, account_type="特定")["shares"] == 30
    assert _holding(db, account_type="NISA")["shares"] == 100


def test_api_buy_without_account_type_registers_without_choice(
        client, db):
    # 口座区分なしの登録は基点があっても従来どおり（連動しない）。
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    payload = _buy_payload(shares=100, executed_shares=100)
    del payload["account_type"]
    r = client.post("/api/v1/buys", json=payload)
    assert r.status_code == 201, r.text
    assert _delta_events(db) == []
    assert _holding(db)["shares"] == 100


def test_api_buy_execution_after_baseline_registers_without_choice(
        client, db):
    # 約定日が基点より後の約定追加は選択なしで登録できる。
    _seed_stock(db)
    lot = _buy_order(client)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    r = client.post(
        f"/api/v1/buys/{lot['id']}/executions",
        json=_execution_payload(executed_date=d(-5).isoformat()))
    assert r.status_code == 200, r.text
    assert r.json()["executed_shares"] == 30
    events = _delta_events(db)
    assert len(events) == 1
    assert not events[0]["not_in_baseline"]
    assert _holding(db)["shares"] == 130


# ------------------------------------------------------------ 画面


def test_history_has_baseline_choice_dialog_with_numbers_and_resend(
        client, db):
    _seed_stock(db)
    _buy_order(client)
    html = client.get("/orders-and-stock-events").text
    # 選択ダイアログ（部品目録のダイアログ）が存在し、409 の応答の
    # 数字（基点の日付・一覧時点の株数・反映した場合／しない場合の
    # 現在の株数）を表示する欄を持つ。
    assert '<dialog class="dlg"' in html
    dialogs = html.split('<dialog class="dlg"')[1:]
    assert any("baseline" in seg[:4000] for seg in dialogs), (
        "基点の選択ダイアログがありません")
    for field in ("baseline_date", "baseline_shares",
                  "shares_if_included", "shares_if_not_included"):
        assert field in html, field
    # 送信側は 409（選択が必要）を判別し、利用者の選択を
    # baseline_included として再送する仕組みを持つ（売買登録と
    # 約定追加のどちらの送信からも使える形でページに存在する）。
    assert "409" in html
    assert "baseline_included" in html
