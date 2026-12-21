"""Benefit value range: BenefitIn.benefit_value must be between
0 and 1,000,000 yen inclusive (#160, #616).

Maintenance finding S4 (2026-12-01): the dividend/benefit master's
``benefit_value`` (the yen-equivalent value of a shareholder benefit)
carried no range validation, so a negative value -- which has no
meaning for a benefit amount -- was stored as-is. The API must enforce
the same lower bound the input implies:

- negative values are rejected with 422 and nothing is stored;
- 0 is the boundary and is accepted;
- positive values are accepted as before;
- None (unset / explicit null) is accepted as before.

Issue #616 adds an upper bound of 1,000,000 yen (100万円): values
above it, and infinity, are rejected with 422, nothing is stored,
and the error detail names the ``benefit_value`` field and the
limit (or that the value must be finite), so the reason is clear.
Exactly 1,000,000 is the boundary and is accepted.
"""
import pytest

from conftest import seed_settings, seed_stock_holding


def _stored_benefit_value(db):
    row = db.execute(
        "SELECT benefit_value FROM benefits WHERE code = '9999'"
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


def _assert_rejected_with_reason(r, *, limit_in_reason):
    assert r.status_code == 422, r.text
    detail = r.json().get("detail")
    assert isinstance(detail, list), detail
    entries = [
        e for e in detail
        if isinstance(e, dict)
        and e.get("loc", [None])[-1] == "benefit_value"
    ]
    assert entries, detail
    reason = str(entries).lower().replace(",", "").replace("_", "")
    if limit_in_reason:
        # 上限を超えた理由が分かること（上限額がエラーに含まれる）。
        assert "1000000" in reason, detail
    else:
        assert "1000000" in reason or "finite" in reason, detail


@pytest.mark.parametrize("bad", [1_000_000.01, 1_000_001, 1_000_000_000])
def test_benefit_value_over_upper_bound_rejected_and_not_stored(
        client, db, bad):
    seed_stock_holding(db)  # seed benefit_value is 5000
    assert _stored_benefit_value(db) == 5000.0
    r = client.put(
        "/api/v1/dividend-benefits/9999", json={"benefit_value": bad}
    )
    _assert_rejected_with_reason(r, limit_in_reason=True)
    assert _stored_benefit_value(db) == 5000.0
    assert client.get("/api/v1/dividend-benefits/9999").json()[
        "benefit_value"
    ] == 5000.0


def test_benefit_value_at_upper_bound_accepted(client, db):
    seed_stock_holding(db)
    r = client.put(
        "/api/v1/dividend-benefits/9999", json={"benefit_value": 1_000_000}
    )
    assert r.status_code == 200, r.text
    assert r.json()["benefit_value"] == 1_000_000.0
    assert _stored_benefit_value(db) == 1_000_000.0


@pytest.mark.parametrize(
    "body", [b'{"benefit_value": Infinity}', b'{"benefit_value": 1e400}'])
def test_benefit_value_infinity_rejected_and_not_stored(client, db, body):
    seed_stock_holding(db)  # seed benefit_value is 5000
    assert _stored_benefit_value(db) == 5000.0
    r = client.put(
        "/api/v1/dividend-benefits/9999", content=body,
        headers={"Content-Type": "application/json"},
    )
    _assert_rejected_with_reason(r, limit_in_reason=False)
    assert _stored_benefit_value(db) == 5000.0
    assert client.get("/api/v1/dividend-benefits/9999").json()[
        "benefit_value"
    ] == 5000.0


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
