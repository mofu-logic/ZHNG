"""Issue #583「優待がある銘柄はすべて配当・優待マスタ画面に出て、
体感額・内容を編集できる」の仕様テスト。

背景: マスタ画面・API（/master、/api/v1/dividend-benefits）は
dividend_benefits を主表に benefits を LEFT JOIN し、更新・削除も
マスタ行の存在を前提にする。一方 benefits 行だけは買い注文追加時の
優待選択（apply_benefit_status_always）や実績合わせで生まれるため、
優待「あり」でもマスタ画面に出ず、体感額・内容を編集できなかった。

コーディネーター決定（メンバー規則で解消する）:
- 優待状態を「あり」に書く入口で dividend_benefits 行も作る。
  実装は中央の _upsert_benefit_status 等に寄せる。
- 既存の「あり」でマスタ行が無い銘柄はマイグレーションで補填する。
- 画面自体は残す。

このファイルが固定する振る舞い:
1. 買い注文追加で優待「あり」を付けた銘柄が
   GET /api/v1/dividend-benefits（一覧・単体）と /master 画面に出る。
2. 実績に合わせる（align）で「あり」を付けた銘柄も同様に出る。
   （この経路は現行でもマスタに出ることを確認済みで、回帰防止
   として固定する。赤になるのは買い注文追加の経路。）
3. その銘柄の体感額・内容を PUT /api/v1/dividend-benefits/{code}
   で編集でき、GET に反映される。
4. 「あり」に書く中央の入口（apply_benefit_status_always /
   apply_benefit_status_change）自体がマスタ行を作る
   （入口ごとに作り忘れる形に戻さないための固定）。
5. 「なし」「未設定」を書いてもマスタ行は作られない
   （優待の無い銘柄でマスタを汚さない）。
6. 「あり」の後に「廃止」へ変わってもマスタからは消えない
   （廃止タグ付きで残る従来表示の前提）。
7. マイグレーション: 現行 head（0036_policy_unify）時点で
   「あり」だがマスタ行が無い銘柄は、upgrade head で補填される。
   「なし」「未設定」の銘柄は補填されない。既にマスタ行がある
   銘柄はそのまま（重複・上書きなし）。

仕様に無い点は固定しない: マスタ行が無い状態で直接「廃止」を
書いた場合にマスタ行を作るかどうかは未指定のためテストしない。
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
    """stocks 行だけを置く（マスタ行も benefits 行も無い状態）。"""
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
    return db.execute(
        "SELECT 1 FROM dividend_benefits WHERE code = %s", (code,)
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
    # マスタ行も benefits 行も無い保有銘柄。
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


# ------------------------------------------- 4. 中央の入口がマスタ行を作る


def test_apply_benefit_status_always_ari_creates_master_row(db):
    _seed_stock_only(db, code="9999")
    assert apply_benefit_status_always(db, "9999", "あり") is True
    db.commit()
    assert _master_row_exists(db, "9999"), (
        "apply_benefit_status_always で「あり」を書いても"
        "dividend_benefits 行が作られていません"
    )


def test_apply_benefit_status_change_ari_creates_master_row(db):
    _seed_stock_only(db, code="9999")
    assert apply_benefit_status_change(db, "9999", "あり") is True
    db.commit()
    assert _master_row_exists(db, "9999"), (
        "apply_benefit_status_change で「あり」を書いても"
        "dividend_benefits 行が作られていません"
    )


# --------------------------------- 5. 「なし」「未設定」では作られない


@pytest.mark.parametrize("status", ["なし", "未設定"])
def test_buy_without_benefit_does_not_create_master_row(
        client, db, status):
    _seed_stock_only(db, code="9999")
    r = _buy(client, benefit_status=status)
    assert r.status_code == 201, r.text
    assert "9999" not in _master_codes(client)
    assert not _master_row_exists(db, "9999")


# --------------------------------- 6. 「廃止」へ変わってもマスタに残る


def test_buy_ari_then_haishi_stays_in_master_list(client, db):
    _seed_stock_only(db, code="9999")
    r = _buy(client, benefit_status="あり")
    assert r.status_code == 201, r.text
    r = _buy(client, benefit_status="廃止")
    assert r.status_code == 201, r.text

    rows = _master_codes(client)
    assert "9999" in rows
    assert rows["9999"]["benefit_status"] == "廃止"


# ------------------------------------------------- 7. マイグレーション補填


def test_migration_backfills_master_row_for_existing_ari(scratch_db):
    """現行 head 時点で「あり」だがマスタ行が無い銘柄を補填する。

    既存テストの型（scratch_db + run_alembic で特定リビジョンへ
    upgrade してから種を入れ、upgrade head で検証する）に合わせる。
    """
    db = scratch_db
    url = scratch_db_url(db.info.dbname)
    run_alembic(url, "upgrade", CURRENT_HEAD)

    # 9999: 「あり」だがマスタ行なし（補填対象）。
    # 9998: 「なし」でマスタ行なし（補填しない）。
    # 9997: 「未設定」でマスタ行なし（補填しない）。
    # 9996: 「あり」でマスタ行あり（そのまま、重複しない）。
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
            "SELECT code FROM dividend_benefits"
        ).fetchall()
    }
    assert "9999" in codes, (
        "既存の優待「あり」銘柄（マスタ行なし）が"
        "マイグレーションで補填されていません"
    )
    assert "9998" not in codes
    assert "9997" not in codes
    assert codes == {"9996", "9999"}

    # 補填後も優待状態そのものは変わらない。
    status = db.execute(
        "SELECT benefit_status FROM benefits WHERE code = '9999'"
    ).fetchone()[0]
    assert status == "あり"

    # 再適用（upgrade head の再実行）でも壊れず、行は増えない。
    run_alembic(url, "upgrade", "head")
    count = db.execute(
        "SELECT count(*) FROM dividend_benefits WHERE code = '9999'"
    ).fetchone()[0]
    assert count == 1
