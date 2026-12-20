"""Issue #605「購入候補＋保有銘柄分の優待レコードがある形にする」の
仕様テスト。

仕様:
- 購入候補＋保有銘柄（重複なし）分の優待レコード（benefits）が
  ある形にする。
- 候補登録時と保有になったときに優待の行を作る。
- 既存分も補填する。
- 状態の初期値は「未設定」。
- 仕様に無い画面変更はしない（本ファイルでは画面を固定しない）。

「保有になる経路」の洗い出し（現行コード、2026-12-21 時点）:
保有行（holdings）はすべて保有イベントからの再導出で生まれる。
単一キーの再導出は app.core.linkage._rebuild_key、全キーの
再構築は app.core.derivation.rebuild_holdings（本番の呼び出し元
なし）で、どちらも現行は dividend_benefits（マスタ行、#114 の
メンバー規則）だけを作り benefits は作らない。利用者向けの
入口としては次の経路で初めて保有になる:

1. 保有登録 POST /api/v1/holdings（create_holding →
   基点配置 → _rebuild_key）
2. 保有インポート POST /api/v1/holdings/import
   （apply_import_baseline → 基点配置 → _rebuild_key）
3. 買い注文の連動登録 POST /api/v1/buys（口座指定・約定分あり
   → _apply_buy_delta → _rebuild_key）。優待状態を送らない
   場合でも行が要る（送った場合に benefits が生まれるのは
   #252 の既存振る舞いで、本仕様の対象ではない）。
4. 買い注文への約定追加 POST /api/v1/buys/{id}/executions
   （注文中はまだ保有ではなく、約定で初めて保有になる）
5. その他の取得 POST /api/v1/stock-events
   kind="other_acquisition"（保有の無いキーへの取得）
6. 銘柄変更 POST /api/v1/stock-events kind="code_change"
   （新しい銘柄コードが保有になる）

既に保有の銘柄に対する操作（実績に合わせる・移管・分割併合・
単価付け替え・売り・訂正・削除など）では新しい銘柄は保有に
ならないため、個別には固定しない。ただし訂正・削除の巻き戻し
などで保有が復活する経路も _rebuild_key を通るため、実装を
再導出の中央に寄せればそちらも同時に満たされる。

解釈として固定する点（仕様文からの読み取り）:
- 対象は「購入候補 ∪ 保有銘柄」なので、保有になっていない
  登録（0株の保有登録、注文中の買い、口座未指定で保有に
  連動しない買い）では行を作らない。
- 既に benefits 行がある銘柄では、初期値「未設定」で上書き
  せず、既存の状態・体感額をそのまま残す（重複なし）。
- 既存分の補填は #583 と同じくマイグレーションで行う前提で、
  現行 head（0037_benefit_master_backfill）時点の候補・保有に
  行が無ければ「未設定」で補填され、候補でも保有でもない
  銘柄は補填されない。既存行は上書きしない。

固定しない点: 候補削除・全売却などで対象から外れた銘柄の
benefits 行を消すかどうか（仕様に無い。履歴として残る前提を
崩さないためテストしない）。
"""
import datetime

import httpx
from conftest import run_alembic, scratch_db_url
from test_fetch import make_fake_client

from app.config import JST

# 現行 head。実装担当はこの上に補填マイグレーションを積む前提。
CURRENT_HEAD = "0037_benefit_master_backfill"

BROKER = "テスト証券"
TODAY = datetime.datetime.now(JST).date()


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


# ------------------------------------------------------------ seed 補助


def _seed_stock(db, code="9999", name="テスト銘柄"):
    # market / industry まで埋め、銘柄解決の取得経路に入らない形。
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, '東証（プライム）', '情報・通信業')"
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


def _benefit_rows(db, code="9999"):
    return db.execute(
        "SELECT * FROM benefits WHERE code = %s", (code,)
    ).fetchall()


def _assert_benefit_unset(db, code="9999", context=""):
    rows = _benefit_rows(db, code)
    assert len(rows) == 1, (
        f"{context}優待レコード（benefits）が1行ありません: {rows!r}"
    )
    assert rows[0]["benefit_status"] == "未設定", (
        f"{context}優待レコードの初期値が「未設定」ではありません: "
        f"{rows[0]['benefit_status']!r}"
    )


def _assert_no_benefit(db, code="9999", context=""):
    rows = _benefit_rows(db, code)
    assert rows == [], (
        f"{context}保有になっていないのに優待レコードが"
        f"作られています: {rows!r}"
    )


def _add_holding(client, **over):
    payload = {
        "code": "9999",
        "broker": BROKER,
        "account_type": "特定",
        "avg_price": 800,
        "shares": 100,
    }
    payload.update(over)
    return client.post("/api/v1/holdings", json=payload)


def _buy(client, **over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "avg_price": 1000,
        "shares": 100,
        "executed_shares": 100,
        "executed_date": d(-10).isoformat(),
        "status": "約定済",
        "account_type": "特定",
        "broker": BROKER,
    }
    payload.update(over)
    return client.post("/api/v1/buys", json=payload)


# ------------------------------------------------------- 候補登録時


def test_candidate_registration_creates_benefit_record(
        client, db, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201, r.text
    _assert_benefit_unset(db, code="7777", context="候補登録後: ")


def test_candidate_registration_preserves_existing_benefit(
        client, db, monkeypatch):
    # 既に優待「あり」（体感額つき）の銘柄を候補に登録しても、
    # 初期値「未設定」で上書きしない。
    _seed_stock(db, code="7777")
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES ('7777', 'あり', 3000)"
    )
    db.commit()
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201, r.text
    rows = _benefit_rows(db, code="7777")
    assert len(rows) == 1
    assert rows[0]["benefit_status"] == "あり"
    assert float(rows[0]["benefit_value"]) == 3000


# --------------------------------------------------------- 保有登録


def test_holding_registration_creates_benefit_record(client, db):
    _seed_stock(db)
    _seed_broker(db)
    r = _add_holding(client)
    assert r.status_code == 201, r.text
    _assert_benefit_unset(db, context="保有登録後: ")


def test_holding_registration_second_key_keeps_single_record(
        client, db):
    # 同じ銘柄が別口座でも保有になっても、優待レコードは
    # 銘柄ごとに1行だけ（重複なし）。
    _seed_stock(db)
    _seed_broker(db)
    assert _add_holding(client).status_code == 201
    r = _add_holding(client, account_type="NISA")
    assert r.status_code == 201, r.text
    _assert_benefit_unset(db, context="別口座の保有登録後: ")


def test_holding_registration_zero_shares_creates_no_record(
        client, db):
    # 0株登録は保有にならない（保有行は残らない）ので作らない。
    _seed_stock(db)
    _seed_broker(db)
    r = _add_holding(client, shares=0)
    assert r.status_code == 201, r.text
    _assert_no_benefit(db, context="0株の保有登録後: ")


# ----------------------------------------------------- 保有インポート


def test_holding_import_creates_benefit_record(client, db):
    _seed_stock(db)
    _seed_broker(db)
    csv_bytes = (
        "コード,口座,平均取得単価,株数\n"
        "9999,特定,800,100\n"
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
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    _assert_benefit_unset(db, context="保有インポート後: ")


# ------------------------------------------------------------- 買い


def test_linked_buy_creates_benefit_record_without_status(client, db):
    # 優待状態を送らない連動買いでも、保有になった時点で
    # 「未設定」の行が作られる。
    _seed_stock(db)
    _seed_broker(db)
    r = _buy(client)
    assert r.status_code == 201, r.text
    _assert_benefit_unset(db, context="連動買い登録後: ")


def test_buy_order_creates_record_only_when_executed(client, db):
    # 注文中はまだ保有ではない。約定追加で保有になった時点で作る。
    _seed_stock(db)
    _seed_broker(db)
    r = _buy(client, status="注文中", executed_shares=0,
             executed_date=None)
    assert r.status_code == 201, r.text
    _assert_no_benefit(db, context="注文中の買い登録後: ")

    lot_id = r.json()["id"]
    r = client.post(
        f"/api/v1/buys/{lot_id}/executions",
        json={
            "executed_date": d(-5).isoformat(),
            "executed_shares": 100,
            "price": 1000,
        },
    )
    assert r.status_code == 200, r.text
    _assert_benefit_unset(db, context="約定追加後: ")


def test_buy_without_account_type_creates_no_record(client, db):
    # 口座未指定の買いは保有に連動しないので作らない。
    _seed_stock(db)
    _seed_broker(db)
    r = _buy(client, account_type=None)
    assert r.status_code == 201, r.text
    _assert_no_benefit(db, context="口座未指定の買い登録後: ")


# --------------------------------------------------------- 株式イベント


def test_other_acquisition_creates_benefit_record(client, db):
    _seed_stock(db)
    _seed_broker(db)
    r = client.post(
        "/api/v1/stock-events",
        json={
            "kind": "other_acquisition",
            "code": "9999",
            "account_type": "特定",
            "broker": BROKER,
            "shares": 100,
            "price": 800,
            "event_date": d(-5).isoformat(),
        },
    )
    assert r.status_code == 201, r.text
    _assert_benefit_unset(db, context="その他の取得後: ")


def test_code_change_creates_benefit_record_for_new_code(client, db):
    # 銘柄変更で新しい銘柄コードが保有になったら、その銘柄の
    # 優待レコード（初期値「未設定」）が作られる。
    _seed_stock(db)
    _seed_stock(db, code="8888", name="新テスト銘柄")
    _seed_broker(db)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('9999', '特定', %s, 900, 100)",
        (BROKER,),
    )
    db.commit()
    r = client.post(
        "/api/v1/stock-events",
        json={
            "kind": "code_change",
            "code": "9999",
            "new_code": "8888",
            "event_date": d(-5).isoformat(),
            "allocated_shares": 50,
        },
    )
    assert r.status_code == 201, r.text
    _assert_benefit_unset(db, code="8888", context="銘柄変更後: ")


# ------------------------------------------------- 既存分の補填


def test_migration_backfills_benefit_records_for_candidates_and_holdings(
        scratch_db):
    """現行 head 時点で候補・保有だが benefits 行が無い銘柄を補填する。

    既存テストの型（scratch_db + run_alembic で特定リビジョンへ
    upgrade してから種を入れ、upgrade head で検証する）に合わせる。
    """
    db = scratch_db
    url = scratch_db_url(db.info.dbname)
    run_alembic(url, "upgrade", CURRENT_HEAD)

    # 9999: 候補のみ・行なし（補填対象）。
    # 9998: 保有のみ・行なし（補填対象。別口座の保有もあり）。
    # 9997: 候補かつ保有・行なし（補填対象、1行だけ）。
    # 9996: 候補だが既に「あり」（上書きしない）。
    # 9995: 保有だが既に「なし」（上書きしない）。
    # 9994: 候補でも保有でもない（補填しない）。
    for code in ("9999", "9998", "9997", "9996", "9995", "9994"):
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, 'テスト銘柄', '東証')",
            (code,),
        )
    for code in ("9999", "9997", "9996"):
        db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    for code, account_type in (("9998", "特定"), ("9998", "NISA"),
                               ("9997", "特定"), ("9995", "特定")):
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, %s, 800, 100)",
            (code, account_type),
        )
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES ('9996', 'あり', 3000)"
    )
    db.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " VALUES ('9995', 'なし')"
    )
    db.commit()

    run_alembic(url, "upgrade", "head")

    rows = {
        row[0]: row[1] for row in db.execute(
            "SELECT code, benefit_status FROM benefits"
        ).fetchall()
    }
    assert rows.get("9999") == "未設定", (
        "既存の購入候補（benefits 行なし）がマイグレーションで"
        "補填されていません"
    )
    assert rows.get("9998") == "未設定", (
        "既存の保有銘柄（benefits 行なし）がマイグレーションで"
        "補填されていません"
    )
    assert rows.get("9997") == "未設定", (
        "候補かつ保有の既存銘柄がマイグレーションで"
        "補填されていません"
    )
    assert rows.get("9996") == "あり", "既存の「あり」が上書きされました"
    assert rows.get("9995") == "なし", "既存の「なし」が上書きされました"
    assert "9994" not in rows, (
        "候補でも保有でもない銘柄まで補填されています"
    )
    assert set(rows) == {"9999", "9998", "9997", "9996", "9995"}

    # 既存行の体感額もそのまま残る。
    value = db.execute(
        "SELECT benefit_value FROM benefits WHERE code = '9996'"
    ).fetchone()[0]
    assert float(value) == 3000

    # 再適用（upgrade head の再実行）でも壊れず、行は増えない。
    run_alembic(url, "upgrade", "head")
    count = db.execute("SELECT count(*) FROM benefits").fetchone()[0]
    assert count == 5
