"""Benefit value range: BenefitIn.benefit_value must be 0 or more (#160).

Maintenance finding S4 (2026-12-01): the dividend/benefit master's
``benefit_value`` (the yen-equivalent value of a shareholder benefit)
carried no range validation, so a negative value -- which has no
meaning for a benefit amount -- was stored as-is. The API must enforce
the same lower bound the input implies:

- negative values are rejected with 422 and nothing is stored;
- 0 is the boundary and is accepted;
- positive values are accepted as before;
- None (unset / explicit null) is accepted as before.

There is no upper bound.
"""
import pytest

from conftest import seed_settings, seed_stock_holding


def _stored_benefit_value(db):
    row = db.execute(
        "SELECT benefit_value FROM dividend_benefits WHERE code = '9999'"
    ).fetchone()
    return None if row["benefit_value"] is None else float(row["benefit_value"])


@pytest.mark.parametrize("bad", [-1, -0.01])
def test_benefit_value_negative_rejected_and_not_stored(client, db, bad):
    seed_stock_holding(db)  # seed benefit_value is 5000
    assert _stored_benefit_value(db) == 5000.0
    r = client.put(
        "/api/v1/dividend-benefits/9999", json={"benefit_value": bad}
    )
    assert r.status_code == 422, bad
    # A rejected update stores nothing: the previous value remains,
    # both in the database and through the API.
    assert _stored_benefit_value(db) == 5000.0
    assert client.get("/api/v1/dividend-benefits/9999").json()[
        "benefit_value"
    ] == 5000.0


def test_benefit_value_zero_accepted(client, db):
    seed_stock_holding(db)
    r = client.put(
        "/api/v1/dividend-benefits/9999", json={"benefit_value": 0}
    )
    assert r.status_code == 200
    assert r.json()["benefit_value"] == 0.0
    assert _stored_benefit_value(db) == 0.0


def test_benefit_value_positive_accepted(client, db):
    seed_stock_holding(db)
    r = client.put(
        "/api/v1/dividend-benefits/9999", json={"benefit_value": 6000}
    )
    assert r.status_code == 200
    assert r.json()["benefit_value"] == 6000.0
    assert _stored_benefit_value(db) == 6000.0


def test_benefit_value_none_accepted(client, db):
    seed_stock_holding(db)
    r = client.put(
        "/api/v1/dividend-benefits/9999", json={"benefit_value": None}
    )
    assert r.status_code == 200
    assert r.json()["benefit_value"] is None
    assert _stored_benefit_value(db) is None


# ------------------------------------------ 422 failure dialog (R1 regression)

MASTER_422_MESSAGE = "優待体感額は0以上で入力してください"


def test_master_save_error_dialog_uses_only_string_detail(client, db):
    # FastAPI の 422 では detail が検証エラーの配列になるため、それを
    # そのまま showDialog に渡すと「[object Object]」と表示される。
    # settings.html の showBrokerError の先例に倣い、detail が文字列の
    # ときだけ使い、422 では具体的な案内文を出すこと。
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/master").text
    assert "typeof d.detail" in page and "'string'" in page, page
    assert "d.detail ||" not in page, page
    assert MASTER_422_MESSAGE in page


def test_master_negative_value_422_detail_is_list_and_guidance_exists(client, db):
    # 画面から到達可能な経路: 負値を PUT すると 422 で detail は配列。
    # その場合でも、失敗ダイアログに出せる具体的な案内文が画面にあること。
    seed_settings(db)
    seed_stock_holding(db)
    r = client.put(
        "/api/v1/dividend-benefits/9999", json={"benefit_value": -1}
    )
    assert r.status_code == 422
    assert isinstance(r.json().get("detail"), list)
    page = client.get("/master").text
    assert "保存できませんでした" in page
    assert MASTER_422_MESSAGE in page
    assert "d.detail ||" not in page, page
