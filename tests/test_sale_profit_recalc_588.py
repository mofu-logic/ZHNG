"""Issue #588: 売却損益を保有の再導出に追随させる。

仕様:
- 保有を再導出する操作（基点の訂正、買い履歴の訂正・削除など）の
  後、その銘柄（キー）の売却損益 sales.profit / buy_price も
  再計算する。再計算の物差しは既存の訂正時再計算と同じで、各売り
  約定について「その約定を除いた、導出の処理順でその約定の直前
  までの平均取得単価」から (売値 - 平均取得単価) x 株数を求める。
  具体例: 100株を1,000円で買い1,200円で売ると損益20,000円。
  買いの単価を900円に訂正したら損益は30,000円になる。
- 売却後の分割・併合は過去の売却損益に影響しない（売り約定より
  後のイベントは、その売りの直前の平均に入らない）。基点配置
  （実績合わせ）も、売りより後の基点は過去の売りに影響しない。
- 逆に、売りより前の出来事を後から登録・訂正・削除した場合は、
  その売りの損益も新しい導出に追随する。
- 連動していない売り（口座区分なし・差分イベントなし）の手入力
  損益と、約定のない売りの損益なし（NULL）は書き換えない。
- 買いを削除して売りの取得単価の根拠が無くなったら、損益と
  取得単価は NULL に戻る（既存の再計算の扱い）。

現行コードの経路の棚卸し（このテスト作成時点）:
- 売却損益の再計算は core/sale_profit.py の
  _recalculate_sale_profit が担い、呼び出しは売買訂正
  （core/corrections.py の _apply_correction）だけ。買い訂正は
  同じキーの全売り、売り訂正はその売り自身を再計算する。
- 保有の再導出（core/linkage.py の _rebuild_key）の呼び出し側は
  多いが、訂正以外は損益を再計算しない: 基点訂正
  (baseline_corrections)、基点配置=保有登録・実績合わせ・
  CSVインポート (baseline_placement)、買い／売りの登録と約定
  追加と削除 (trades、削除は linkage の
  _void_trade_delta_events 経由)、分割・併合とその他の取得と
  株式イベント削除 (stock_events)、移管・単価付け替え・
  銘柄変更 (stock_transfers)、旧モデル変換と旧取引削除
  (legacy_linkage)。

Red の確認（想定）: 買い訂正・売り訂正・売却後の分割／併合・
売却後の実績合わせは現行でも合格するガード。それ以外の
「売りより前の出来事の変化に損益が追随する」テストは、損益が
古い値のまま残るため失敗する想定。セットアップ由来の失敗では
ない（操作自体は成功し、保有の再導出結果も期待どおりである
ことを併せて確認する）。
"""
import datetime

import pytest

from app.config import JST

TODAY = datetime.datetime.now(JST).date()
BROKER = "テスト証券"


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


# ------------------------------------------------------------ seed 補助


def _seed_stock(db, code="9999", name="テスト銘柄"):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, '東証', 'テスト業種')"
        " ON CONFLICT(code) DO NOTHING",
        (code, name),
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


def _assert_holding(db, shares, avg_price, **key):
    holding = _holding(db, **key)
    assert holding is not None, f"保有行がありません: {key}"
    assert holding["shares"] == shares
    assert float(holding["avg_price"]) == pytest.approx(avg_price)


def _sale_row(db, sale_id):
    return db.execute(
        "SELECT * FROM sales WHERE id = %s", (sale_id,)
    ).fetchone()


def _assert_sale(db, sale_id, profit, buy_price):
    row = _sale_row(db, sale_id)
    assert row["profit"] is not None, "損益が NULL です"
    assert float(row["profit"]) == pytest.approx(profit)
    assert row["buy_price"] is not None, "取得単価が NULL です"
    assert float(row["buy_price"]) == pytest.approx(buy_price)


def _seed_baseline(db, on, shares, avg_price, account_type="特定",
                   broker=None, code="9999"):
    """基点イベントと、それと一致する保有行を直接置く。"""
    _seed_stock(db, code)
    row = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, abs_shares, abs_avg_price, event_date)"
        " VALUES (%s,%s,%s,'baseline','manual',NULL,%s,%s,%s)"
        " RETURNING id",
        (code, account_type, broker, shares, avg_price, on),
    ).fetchone()
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s,%s,%s,%s,%s)",
        (code, account_type, broker, avg_price, shares),
    )
    db.commit()
    return row["id"]


# ------------------------------------------------------------ 送信補助


def _buy(client, shares, price, on, account_type="特定", broker=None,
         code="9999", order_shares=None):
    order = order_shares if order_shares is not None else shares
    r = client.post("/api/v1/buys", json={
        "code": code,
        "name": "テスト銘柄",
        "avg_price": price,
        "shares": order,
        "executed_shares": shares,
        "executed_date": d(on).isoformat(),
        "status": "約定済" if shares >= order else "一部約定",
        "account_type": account_type,
        "broker": broker,
    })
    assert r.status_code == 201, r.text
    return r.json()


def _sale(client, shares, price, on, account_type="特定", broker=None,
          code="9999", order_shares=None):
    order = order_shares if order_shares is not None else shares
    r = client.post("/api/v1/sales", json={
        "code": code,
        "name": "テスト銘柄",
        "buy_price": None,
        "sell_price": price,
        "sell_shares": order,
        "executed_shares": shares,
        "executed_date": d(on).isoformat(),
        "status": "自動",
        "account_type": account_type,
        "broker": broker,
    })
    assert r.status_code == 201, r.text
    return r.json()


def _stock_event(client, payload):
    r = client.post("/api/v1/stock-events", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _ratio(client, ratio_from, ratio_to, on, account_type="特定"):
    return _stock_event(client, {
        "kind": "ratio",
        "code": "9999",
        "account_type": account_type,
        "event_date": d(on).isoformat(),
        "ratio_from": ratio_from,
        "ratio_to": ratio_to,
    })


# ------------------------------------------------ 売買の訂正（既存の再計算）


def test_buy_price_correction_recalculates_sale_profit(client, db):
    # 仕様の具体例: 100株@1,000円で買い、100株@1,200円で売る。
    _seed_stock(db)
    lot = _buy(client, 100, 1000, on=-20)
    sale = _sale(client, 100, 1200, on=-10)
    _assert_sale(db, sale["id"], 20000, 1000)

    # 買いの単価を900円に訂正したら損益は30,000円になる。
    r = client.post(f"/api/v1/buys/{lot['id']}/corrections", json={
        "executed_date": d(-20).isoformat(),
        "executed_shares": 100,
        "price": 900,
    })
    assert r.status_code == 204, r.text
    _assert_sale(db, sale["id"], 30000, 900)


def test_sale_price_correction_recalculates_own_profit(client, db):
    _seed_stock(db)
    _buy(client, 100, 1000, on=-20)
    sale = _sale(client, 100, 1200, on=-10)
    _assert_sale(db, sale["id"], 20000, 1000)

    r = client.post(f"/api/v1/sales/{sale['id']}/corrections", json={
        "executed_date": d(-10).isoformat(),
        "executed_shares": 100,
        "price": 1300,
    })
    assert r.status_code == 204, r.text
    _assert_sale(db, sale["id"], 30000, 1000)


# ------------------------------------------------------------ 基点の訂正


def test_baseline_correction_recalculates_sale_profit(client, db):
    # 基点 100株@1,000円の後に100株@1,200円で売る。
    baseline_id = _seed_baseline(db, on=d(-30), shares=100,
                                 avg_price=1000)
    sale = _sale(client, 100, 1200, on=-10)
    _assert_sale(db, sale["id"], 20000, 1000)
    # 連動しない売り（口座区分なし）の手入力損益と、約定のない
    # 売りは、再計算で書き換えない。
    r = client.post("/api/v1/sales", json={
        "code": "9999", "name": "テスト銘柄", "buy_price": 700,
        "sell_price": 1200, "sell_shares": 100, "executed_shares": 100,
        "executed_date": d(-9).isoformat(), "profit": 12345,
        "status": "自動", "account_type": None,
    })
    assert r.status_code == 201, r.text
    manual_sale = r.json()
    order_only = _sale(client, 0, 1300, on=-8, order_shares=100)
    assert _sale_row(db, order_only["id"])["profit"] is None

    # 基点の平均取得単価を900円に訂正する。
    r = client.post(
        f"/api/v1/holding-events/{baseline_id}/corrections", json={
            "event_date": d(-30).isoformat(),
            "abs_shares": 100,
            "abs_avg_price": 900,
        })
    assert r.status_code == 204, r.text

    _assert_sale(db, sale["id"], 30000, 900)
    _assert_sale(db, manual_sale["id"], 12345, 700)
    row = _sale_row(db, order_only["id"])
    assert row["profit"] is None
    assert row["buy_price"] is None


# ------------------------------------------------------------ 売買の削除


def test_buy_deletion_recalculates_sale_profit(client, db):
    _seed_stock(db)
    _buy(client, 100, 1000, on=-30)
    lot2 = _buy(client, 100, 2000, on=-25)
    # 平均1,500円のときに100株@1,800円で売る。
    sale = _sale(client, 100, 1800, on=-20)
    _assert_sale(db, sale["id"], 30000, 1500)

    # 2件目の買いを削除すると売り時点の平均は1,000円に戻る。
    r = client.delete(f"/api/v1/buys/{lot2['id']}")
    assert r.status_code == 204, r.text
    assert _holding(db) is None
    _assert_sale(db, sale["id"], 80000, 1000)


def test_buy_deletion_without_cost_basis_clears_sale_profit(client, db):
    _seed_stock(db)
    lot = _buy(client, 100, 1000, on=-20)
    sale = _sale(client, 100, 1200, on=-10)
    _assert_sale(db, sale["id"], 20000, 1000)

    # 唯一の買いを削除すると取得単価の根拠が無くなる。
    r = client.delete(f"/api/v1/buys/{lot['id']}")
    assert r.status_code == 204, r.text
    row = _sale_row(db, sale["id"])
    assert row["profit"] is None
    assert row["buy_price"] is None


def test_sale_deletion_recalculates_later_sale_profit(client, db):
    _seed_stock(db)
    _buy(client, 100, 1000, on=-40)
    sale1 = _sale(client, 100, 1200, on=-30)
    _buy(client, 100, 2000, on=-20)
    # 1件目の売りで保有が尽き、2件目の買いの単価2,000円が平均。
    sale2 = _sale(client, 100, 2500, on=-10)
    _assert_sale(db, sale2["id"], 50000, 2000)

    # 1件目の売りを削除すると、2件目の売りの直前は
    # 100株@1,000円 + 100株@2,000円 = 200株@1,500円になる。
    r = client.delete(f"/api/v1/sales/{sale1['id']}")
    assert r.status_code == 204, r.text
    _assert_holding(db, 100, 1500)
    _assert_sale(db, sale2["id"], 100000, 1500)


# ------------------------------------------ 売りより前の売買の後からの登録


def test_backdated_buy_registration_recalculates_sale_profit(client, db):
    _seed_stock(db)
    _buy(client, 100, 2000, on=-30)
    sale = _sale(client, 100, 2500, on=-20)
    _assert_sale(db, sale["id"], 50000, 2000)

    # 売りより前の買い（100株@1,000円）を後から登録する。
    _buy(client, 100, 1000, on=-35)
    _assert_holding(db, 100, 1500)
    _assert_sale(db, sale["id"], 100000, 1500)


def test_buy_execution_addition_recalculates_sale_profit(client, db):
    _seed_stock(db)
    lot = _buy(client, 100, 2000, on=-30, order_shares=200)
    sale = _sale(client, 100, 2500, on=-20)
    _assert_sale(db, sale["id"], 50000, 2000)

    # 売りより前の約定（100株@1,000円）を後から追加する。
    r = client.post(f"/api/v1/buys/{lot['id']}/executions", json={
        "executed_date": d(-25).isoformat(),
        "executed_shares": 100,
        "price": 1000,
    })
    assert r.status_code == 200, r.text
    _assert_holding(db, 100, 1500)
    _assert_sale(db, sale["id"], 100000, 1500)


def test_backdated_sale_registration_recalculates_later_sale(client, db):
    _seed_stock(db)
    _buy(client, 100, 1000, on=-50)
    _buy(client, 100, 2000, on=-40)
    # 平均1,500円のときに100株@2,500円で売る。
    sale_b = _sale(client, 100, 2500, on=-10)
    _assert_sale(db, sale_b["id"], 100000, 1500)

    # 2件目の買いより前に100株@1,200円で売っていた分を
    # 後から登録すると、後の売りの直前は100株@2,000円になる。
    sale_a = _sale(client, 100, 1200, on=-45)
    _assert_sale(db, sale_a["id"], 20000, 1000)
    _assert_sale(db, sale_b["id"], 50000, 2000)


# ------------------------------------------------------------ 分割・併合


def test_split_before_sale_registered_later_recalculates(client, db):
    _seed_stock(db)
    _buy(client, 100, 1000, on=-30)
    sale = _sale(client, 50, 1200, on=-10)
    _assert_sale(db, sale["id"], 10000, 1000)

    # 売りより前の1→2分割を後から登録すると、売りの直前は
    # 200株@500円だったことになる。
    _ratio(client, 1, 2, on=-20)
    _assert_holding(db, 150, 500)
    _assert_sale(db, sale["id"], 35000, 500)


def test_consolidation_before_sale_registered_later_recalculates(
        client, db):
    _seed_stock(db)
    _buy(client, 200, 500, on=-30)
    sale = _sale(client, 50, 1200, on=-10)
    _assert_sale(db, sale["id"], 35000, 500)

    # 売りより前の2→1併合を後から登録すると、売りの直前は
    # 100株@1,000円だったことになる。
    _ratio(client, 2, 1, on=-20)
    _assert_holding(db, 50, 1000)
    _assert_sale(db, sale["id"], 10000, 1000)


def test_split_after_sale_leaves_sale_profit_unchanged(client, db):
    _seed_stock(db)
    _buy(client, 200, 1000, on=-30)
    sale = _sale(client, 100, 1200, on=-20)
    _assert_sale(db, sale["id"], 20000, 1000)

    # 売却後の1→2分割は過去の売却損益に影響しない。
    _ratio(client, 1, 2, on=-10)
    _assert_holding(db, 200, 500)
    _assert_sale(db, sale["id"], 20000, 1000)


def test_consolidation_after_sale_leaves_sale_profit_unchanged(
        client, db):
    _seed_stock(db)
    _buy(client, 200, 1000, on=-30)
    sale = _sale(client, 100, 1200, on=-20)
    _assert_sale(db, sale["id"], 20000, 1000)

    # 売却後の2→1併合は過去の売却損益に影響しない。
    _ratio(client, 2, 1, on=-10)
    _assert_holding(db, 50, 2000)
    _assert_sale(db, sale["id"], 20000, 1000)


def test_stock_event_deletion_recalculates_sale_profit(client, db):
    _seed_stock(db)
    _buy(client, 100, 1000, on=-30)
    split = _ratio(client, 1, 2, on=-20)
    # 分割後の200株@500円から100株@600円で売る。
    sale = _sale(client, 100, 600, on=-10)
    _assert_sale(db, sale["id"], 10000, 500)

    # 分割イベントを削除すると売りの直前は100株@1,000円に戻る。
    r = client.delete(f"/api/v1/stock-events/{split['id']}")
    assert r.status_code == 204, r.text
    assert _holding(db) is None
    _assert_sale(db, sale["id"], -40000, 1000)


# ---------------------------------------------- 移管・その他の取得・銘柄変更


def test_transfer_before_sale_recalculates_destination_sale(client, db):
    _seed_stock(db)
    # 移管元（NISA）: 200株@1,000円を買い、100株@1,200円で売る。
    _buy(client, 200, 1000, on=-40, account_type="NISA")
    source_sale = _sale(client, 100, 1200, on=-35, account_type="NISA")
    _assert_sale(db, source_sale["id"], 20000, 1000)
    # 移管先（特定）: 100株@2,000円を買い、100株@2,500円で売る。
    _buy(client, 100, 2000, on=-30)
    dest_sale = _sale(client, 100, 2500, on=-10)
    _assert_sale(db, dest_sale["id"], 50000, 2000)

    # 売りより前の移管（100株@1,000円）を後から登録すると、
    # 移管先の売りの直前は200株@1,500円になる。移管元の売りは
    # 移管より前なので変わらない。
    _stock_event(client, {
        "kind": "transfer",
        "code": "9999",
        "from_account_type": "NISA",
        "to_account_type": "特定",
        "shares": 100,
        "event_date": d(-20).isoformat(),
    })
    _assert_holding(db, 100, 1500)
    _assert_sale(db, dest_sale["id"], 100000, 1500)
    _assert_sale(db, source_sale["id"], 20000, 1000)


def test_transfer_deletion_recalculates_destination_sale(client, db):
    _seed_stock(db)
    _buy(client, 100, 1000, on=-40, account_type="NISA")
    _buy(client, 100, 2000, on=-30)
    transfer = _stock_event(client, {
        "kind": "transfer",
        "code": "9999",
        "from_account_type": "NISA",
        "to_account_type": "特定",
        "shares": 100,
        "event_date": d(-20).isoformat(),
    })
    # 移管先は200株@1,500円から100株@2,500円で売る。
    sale = _sale(client, 100, 2500, on=-10)
    _assert_sale(db, sale["id"], 100000, 1500)

    # 移管を削除すると売りの直前は100株@2,000円に戻る。
    r = client.delete(f"/api/v1/stock-events/{transfer['id']}")
    assert r.status_code == 204, r.text
    _assert_holding(db, 100, 1000, account_type="NISA")
    _assert_sale(db, sale["id"], 50000, 2000)


def test_other_acquisition_before_sale_recalculates(client, db):
    _seed_stock(db)
    _buy(client, 100, 2000, on=-30)
    sale = _sale(client, 100, 2500, on=-10)
    _assert_sale(db, sale["id"], 50000, 2000)

    # 売りより前のその他の取得（100株@1,000円）を後から登録する。
    _stock_event(client, {
        "kind": "other_acquisition",
        "code": "9999",
        "account_type": "特定",
        "shares": 100,
        "price": 1000,
        "event_date": d(-20).isoformat(),
    })
    _assert_holding(db, 100, 1500)
    _assert_sale(db, sale["id"], 100000, 1500)


def test_code_change_before_sale_recalculates_destination_sale(
        client, db):
    _seed_stock(db)
    _seed_stock(db, code="8888", name="新銘柄")
    # 旧銘柄9999を100株@1,000円、新銘柄8888を100株@2,000円買う。
    _buy(client, 100, 1000, on=-40)
    _buy(client, 100, 2000, on=-30, code="8888")
    sale = _sale(client, 100, 2500, on=-10, code="8888")
    _assert_sale(db, sale["id"], 50000, 2000)

    # 売りより前の銘柄変更（9999→8888、割当100株）を後から
    # 登録すると、新銘柄の売りの直前は200株@1,500円になる。
    _stock_event(client, {
        "kind": "code_change",
        "code": "9999",
        "new_code": "8888",
        "event_date": d(-20).isoformat(),
        "allocated_shares": 100,
    })
    _assert_holding(db, 100, 1500, code="8888")
    _assert_sale(db, sale["id"], 100000, 1500)


# ------------------------------------------------------------ 基点の配置


def test_import_baseline_before_sale_recalculates(client, db):
    _seed_stock(db)
    _seed_broker(db)
    _buy(client, 100, 2000, on=-30, broker=BROKER)
    sale = _sale(client, 100, 2500, on=-10, broker=BROKER)
    _assert_sale(db, sale["id"], 50000, 2000)

    # 売りより前の日付の基点（100株@1,000円）をインポートする。
    csv_bytes = (
        "コード,口座,平均取得単価,株数\n"
        "9999,特定,1000,100\n"
    ).encode("utf-8")
    r = client.post(
        "/api/v1/holdings/import",
        files={"file": ("holdings.csv", csv_bytes, "text/csv")},
        data={
            "code_col": "コード",
            "account_type_col": "口座",
            "avg_price_col": "平均取得単価",
            "shares_col": "株数",
            "broker": BROKER,
            "as_of_kind": "date",
            "as_of_date": d(-20).isoformat(),
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    assert _holding(db, broker=BROKER) is None
    _assert_sale(db, sale["id"], 150000, 1000)


def test_align_after_sale_leaves_sale_profit_unchanged(client, db):
    _seed_stock(db)
    _buy(client, 200, 1000, on=-30)
    sale = _sale(client, 100, 1200, on=-20)
    _assert_sale(db, sale["id"], 20000, 1000)

    # 実績合わせは今日の基点を置く。売りより後の基点は
    # 過去の売却損益に影響しない。
    holding = _holding(db)
    r = client.post(f"/api/v1/holdings/{holding['id']}/align", json={
        "shares": 100,
        "avg_price": 800,
    })
    assert r.status_code == 204, r.text
    _assert_holding(db, 100, 800)
    _assert_sale(db, sale["id"], 20000, 1000)


# ------------------------------------------------------------ 旧モデル


def _legacy_event(db, kind, source_type, source_id, delta,
                  before, after):
    """event_date を持たない旧モデルイベントを1件置く。"""
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, shares_before,"
        " shares_after, avg_price_before, avg_price_after)"
        " VALUES ('9999','特定',NULL,%s,%s,%s,%s,%s,%s,%s,%s)",
        (kind, source_type, source_id, delta,
         before[0], after[0], before[1], after[1]),
    )
    db.commit()


def _legacy_buy_row(db, price, on, shares=100):
    row = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, broker, executed_shares, executed_date)"
        " VALUES ('9999','テスト銘柄',%s,%s,'約定済','特定',NULL,%s,%s)"
        " RETURNING id",
        (price, shares, shares, d(on)),
    ).fetchone()
    db.commit()
    return row["id"]


def test_legacy_buy_deletion_recalculates_sale_profit(client, db):
    # 旧モデルだけのキー: 買い100株@1,000円、買い100株@2,000円、
    # 売り100株@1,800円（損益30,000円、保有100株@1,500円）。
    _seed_stock(db)
    lot1 = _legacy_buy_row(db, 1000, on=-30)
    lot2 = _legacy_buy_row(db, 2000, on=-25)
    sale = db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price,"
        " sell_shares, executed_shares, executed_date, profit, status,"
        " account_type, broker)"
        " VALUES ('9999','テスト銘柄',1500,1800,100,100,%s,30000,"
        " '約定済','特定',NULL) RETURNING id",
        (d(-20),),
    ).fetchone()
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('9999','特定',NULL,1500,100)")
    db.commit()
    _legacy_event(db, "buy", "buy_lot", lot1, 100,
                  (0, None), (100, 1000))
    _legacy_event(db, "buy", "buy_lot", lot2, 100,
                  (100, 1000), (200, 1500))
    _legacy_event(db, "sell", "sale", sale["id"], -100,
                  (200, 1500), (100, 1500))

    # 旧モデルの買いを削除すると変換のうえ再導出され、
    # 売り時点の平均は1,000円に戻る。
    r = client.delete(f"/api/v1/buys/{lot2}")
    assert r.status_code == 204, r.text
    assert _holding(db) is None
    _assert_sale(db, sale["id"], 80000, 1000)


def test_legacy_buy_deletion_adjusting_baseline_recalculates(
        client, db):
    # 開始基点200株@1,500円の後に100株@1,800円で売る。
    # 基点には旧モデルの買い100株@2,000円分が含まれている。
    _seed_baseline(db, on=d(-20), shares=200, avg_price=1500)
    sale = _sale(client, 100, 1800, on=-10)
    _assert_sale(db, sale["id"], 30000, 1500)
    lot = _legacy_buy_row(db, 2000, on=-30)
    _legacy_event(db, "buy", "buy_lot", lot, 100,
                  (100, 1000), (200, 1500))

    # 旧モデルの買いを削除すると基点が100株@1,000円に
    # 差し引かれ、売りの損益も追随する。
    r = client.delete(f"/api/v1/buys/{lot}")
    assert r.status_code == 204, r.text
    assert _holding(db) is None
    _assert_sale(db, sale["id"], 80000, 1000)


# ------------------------------------------ 明示入力と応答・DBの一致（要対応1）


def test_explicit_buy_price_and_profit_at_linked_sale_registration(
        client, db):
    # 連動した売りは常に導出値が正: 明示入力した buy_price /
    # profit は登録時の再計算で導出値に置き換わり、API応答も
    # DBの最終値と一致する（応答だけ明示入力値のままにならない）。
    _seed_stock(db)
    _buy(client, 100, 1000, on=-10)
    r = client.post("/api/v1/sales", json={
        "code": "9999", "name": "テスト銘柄", "buy_price": 800,
        "sell_price": 1200, "sell_shares": 100,
        "executed_shares": 100, "executed_date": d(-5).isoformat(),
        "profit": 40000, "status": "自動",
        "account_type": "特定", "broker": None,
    })
    assert r.status_code == 201, r.text
    body = r.json()
    row = _sale_row(db, body["id"])
    # 導出値: 平均取得単価1,000円、損益 (1,200-1,000)x100=20,000円。
    assert body["buy_price"] == pytest.approx(1000)
    assert body["profit"] == pytest.approx(20000)
    assert body["buy_price"] == pytest.approx(float(row["buy_price"]))
    assert body["profit"] == pytest.approx(float(row["profit"]))


def test_sale_execution_addition_recalculates_later_sale_profit(
        client, db):
    # 売り約定の後付け追加が、後続の売りの損益に追随する。
    _seed_stock(db)
    _buy(client, 100, 1000, on=-50)
    sale_a = _sale(client, 50, 1200, on=-40, order_shares=200)
    _assert_sale(db, sale_a["id"], 10000, 1000)
    # 残り50株@1,000円に100株@2,000円が加わり平均は約1,666.67円。
    _buy(client, 100, 2000, on=-30)
    sale_b = _sale(client, 100, 2500, on=-20)
    _assert_sale(db, sale_b["id"], 250000 / 3, 5000 / 3)

    # 2件目の買いより前に、1件目の売りへ50株の約定を後付けする。
    # 買いの直前で保有が尽きるため、2件目の買いの単価2,000円が
    # そのまま平均になり、後続の売りの損益も追随する。
    r = client.post(f"/api/v1/sales/{sale_a['id']}/executions", json={
        "executed_date": d(-35).isoformat(),
        "executed_shares": 50,
        "price": 1200,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    row = _sale_row(db, sale_a["id"])
    assert body["profit"] == pytest.approx(20000)
    assert body["buy_price"] == pytest.approx(1000)
    assert body["profit"] == pytest.approx(float(row["profit"]))
    assert body["buy_price"] == pytest.approx(float(row["buy_price"]))
    _assert_sale(db, sale_b["id"], 50000, 2000)
