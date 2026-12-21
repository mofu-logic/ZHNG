"""Issue #583「優待がある銘柄はすべて配当・優待マスタ画面に出て、
体感額・内容を編集できる」の仕様テスト。

背景: 当初マスタ画面・APIは dividend_benefits を主表にし、
優待「あり」でもマスタ行が無い銘柄は画面に出なかった。
#583 のメンバー規則を経て、#614 で dividend_benefits を廃止し
マスタ一覧は benefits の優待「あり」で引く形になった。
本ファイルは「あり」が一覧に出て編集できる振る舞いを固定する。

このファイルが固定する振る舞い:
1. 買い注文追加で優待「あり」を付けた銘柄が
   GET /api/v1/dividend-benefits（一覧・単体）と /master 画面に出る。
2. 実績に合わせる（align）で「あり」を付けた銘柄も同様に出る。
   （この経路は現行でもマスタに出ることを確認済みで、回帰防止
   として固定する。赤になるのは買い注文追加の経路。）
3. その銘柄の体感額・内容を PUT /api/v1/dividend-benefits/{code}
   で編集でき、GET に反映される。
4. 「あり」に書く中央の入口（apply_benefit_status_always /
   apply_benefit_status_change）で一覧に載る状態になる。
5. 「なし」「未設定」を書いても一覧には出ない。
6. 「あり」の後に「廃止」へ変わると一覧からは外れるが
   優待レコードは残る（#614）。
7. マイグレーション: 0036 時点の「あり」銘柄は upgrade head
   後も「あり」のまま残る。
"""
import pytest
from conftest import run_alembic, scratch_db_url, seed_stock_holding

from app.services import (
    apply_benefit_status_always,
    apply_benefit_status_change,
)

# 現行 head。実装担当はこの上に補填マイグレーションを積む前提。
CURRENT_HEAD = "0036_policy_unify"


# ------------------------------------------------------------ seed 補助


def _seed_stock_only(db, code="9999", name="テスト銘柄"):
    """stocks 行だけを置く（benefits 行が無い状態）。"""
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name),
    )
    db.commit()


def _buy(client, code="9999", **extra):
    payload = {"code": code, "name": "テスト銘柄"}
    payload.update(extra)
    return client.post("/api/v1/buys", json=payload)


def _master_codes(client):
    r = client.get("/api/v1/dividend-benefits")
    assert r.status_code == 200, r.text
    return {row["code"]: row for row in r.json()}


def _master_row_exists(db, code):
    # マスタ一覧に載る = benefits の優待「あり」（#614）。
    return db.execute(
        "SELECT 1 FROM benefits WHERE code = %s"
        " AND benefit_status = 'あり'", (code,)
    ).fetchone() is not None


# ------------------------------------------------- 1. 買い注文追加で出る


def test_buy_with_benefit_ari_appears_in_master_list(client, db):
    _seed_stock_only(db, code="9999")
    r = _buy(client, benefit_status="あり")
    assert r.status_code == 201, r.text

    rows = _master_codes(client)
    assert "9999" in rows, (
        "買い注文で優待「あり」を付けた銘柄が"
        "配当・優待マスタ一覧に出ていません"
    )
    assert rows["9999"]["benefit_status"] == "あり"

    single = client.get("/api/v1/dividend-benefits/9999")
    assert single.status_code == 200, single.text
    assert single.json()["benefit_status"] == "あり"


def test_buy_with_benefit_ari_appears_on_master_page(client, db):
    _seed_stock_only(db, code="9999")
    r = _buy(client, benefit_status="あり")
    assert r.status_code == 201, r.text

    page = client.get("/master")
    assert page.status_code == 200, page.text
    assert "9999" in page.text, (
        "買い注文で優待「あり」を付けた銘柄が /master 画面に出ていません"
    )


# --------------------------------------------- 2. 実績に合わせるで出る


def test_align_with_benefit_ari_appears_in_master_list(client, db):
    # benefits 行が無い保有銘柄。
    seed_stock_holding(db, code="9999", dividend=None, benefit=None)
    db.commit()
    assert not _master_row_exists(db, "9999")
    holding_id = db.execute(
        "SELECT id FROM holdings WHERE code = '9999'"
    ).fetchone()["id"]

    r = client.post(
        f"/api/v1/holdings/{holding_id}/align",
        json={"shares": 100, "avg_price": 800, "benefit_status": "あり"},
    )
    assert r.status_code == 204, r.text

    rows = _master_codes(client)
    assert "9999" in rows, (
        "実績に合わせるで優待「あり」を付けた銘柄が"
        "配当・優待マスタ一覧に出ていません"
    )
    assert rows["9999"]["benefit_status"] == "あり"


# ------------------------------------------------------- 3. 編集できる


def test_master_edit_after_buy_ari_updates_value_and_desc(client, db):
    _seed_stock_only(db, code="9999")
    r = _buy(client, benefit_status="あり")
    assert r.status_code == 201, r.text

    r = client.put(
        "/api/v1/dividend-benefits/9999",
        json={"benefit_value": 3000, "benefit_desc": "自社製品詰め合わせ"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["benefit_value"] == 3000
    assert r.json()["benefit_desc"] == "自社製品詰め合わせ"

    single = client.get("/api/v1/dividend-benefits/9999")
    assert single.status_code == 200, single.text
    assert single.json()["benefit_value"] == 3000
    assert single.json()["benefit_desc"] == "自社製品詰め合わせ"
    assert single.json()["benefit_status"] == "あり"


# ------------------------------------------- 4. 中央の入口で一覧に載る


def test_apply_benefit_status_always_ari_creates_master_row(db):
    _seed_stock_only(db, code="9999")
    assert apply_benefit_status_always(db, "9999", "あり") is True
    db.commit()
    assert _master_row_exists(db, "9999")


def test_apply_benefit_status_change_ari_creates_master_row(db):
    _seed_stock_only(db, code="9999")
    assert apply_benefit_status_change(db, "9999", "あり") is True
    db.commit()
    assert _master_row_exists(db, "9999")


# --------------------------------- 5. 「なし」「未設定」では作られない


@pytest.mark.parametrize("status", ["なし", "未設定"])
def test_buy_without_benefit_does_not_create_master_row(
        client, db, status):
    _seed_stock_only(db, code="9999")
    r = _buy(client, benefit_status=status)
    assert r.status_code == 201, r.text
    assert "9999" not in _master_codes(client)
    assert not _master_row_exists(db, "9999")


# --------------------------------- 6. 「廃止」で一覧から外れ記録は残る


def test_buy_ari_then_haishi_leaves_master_list(client, db):
    _seed_stock_only(db, code="9999")
    r = _buy(client, benefit_status="あり")
    assert r.status_code == 201, r.text
    r = _buy(client, benefit_status="廃止")
    assert r.status_code == 201, r.text

    rows = _master_codes(client)
    assert "9999" not in rows
    single = client.get("/api/v1/dividend-benefits/9999")
    assert single.json()["benefit_status"] == "廃止"


# ------------------------------------------------- 7. マイグレーション補填


def test_migration_keeps_existing_ari(scratch_db):
    """0036 時点の「あり」銘柄が head でも「あり」のまま残る。

    既存テストの型（scratch_db + run_alembic で特定リビジョンへ
    upgrade してから種を入れ、upgrade head で検証する）に合わせる。
    """
    db = scratch_db
    url = scratch_db_url(db.info.dbname)
    run_alembic(url, "upgrade", CURRENT_HEAD)

    # 9999/9996: 「あり」。9998: 「なし」。9997: 「未設定」。
    # 9996 には旧マスタ行もある。
    for code, status in (("9999", "あり"), ("9998", "なし"),
                         ("9997", "未設定"), ("9996", "あり")):
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, 'テスト銘柄', '東証')",
            (code,),
        )
        db.execute(
            "INSERT INTO benefits(code, benefit_status) VALUES (%s, %s)",
            (code, status),
        )
    db.execute("INSERT INTO dividend_benefits(code) VALUES ('9996')")
    db.commit()

    run_alembic(url, "upgrade", "head")

    codes = {
        row[0] for row in db.execute(
            "SELECT code FROM benefits WHERE benefit_status = 'あり'"
        ).fetchall()
    }
    assert codes == {"9996", "9999"}

    # 補填後も優待状態そのものは変わらない。
    status = db.execute(
        "SELECT benefit_status FROM benefits WHERE code = '9999'"
    ).fetchone()[0]
    assert status == "あり"

    # 再適用（upgrade head の再実行）でも壊れず、行は増えない。
    run_alembic(url, "upgrade", "head")
    count = db.execute(
        "SELECT count(*) FROM benefits WHERE code = '9999'"
    ).fetchone()[0]
    assert count == 1
