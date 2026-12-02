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

from conftest import seed_stock_holding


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
