"""Issue #887: 公的年金の繰上げ・繰下げ調整の仕様テスト。

調整率は月当たり（繰上げ1か月あたり0.4%減、繰下げ1か月あたり
0.7%増）。受給開始年齢は歳単位入力のため、65歳との差を月数に
換算して掛ける。年間収入は月額×12×調整係数で、円未満は
四捨五入して整数円。調整後も受給開始以降は固定額とする。
"""
import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.core.asset_trend import (
    public_pension_annual_yen, simulate)

API = "/api/v1/asset-trend-graph"
COMBOS = "/api/v1/asset-trend-combinations"


@pytest.mark.parametrize("start_age,expected", [
    # 60歳: 60か月早い → 0.4%×60か月=24%減（76%）
    (60, 912_000),
    # 64歳: 12か月早い → 4.8%減（95.2%）
    (64, 1_142_400),
    # 65歳: 調整なし（100%）
    (65, 1_200_000),
    # 66歳: 12か月遅い → 8.4%増（108.4%）
    (66, 1_300_800),
    # 70歳: 60か月遅い → 42%増（142%）
    (70, 1_704_000),
    # 75歳: 120か月遅い → 84%増（184%）
    (75, 2_208_000),
])
def test_adjustment_rate_is_per_month(start_age, expected):
    # 月額10万円（年額換算120万円）に対する調整後の年間収入。
    # 年単位で掛けると60歳は2.4%減・75歳は7%増になるため、
    # この期待値で月当たりの計算を固定する。
    assert public_pension_annual_yen(100_000, start_age) == expected


def test_annual_yen_rounds_to_integer_yen():
    # 100円／月・61歳: 48か月早い → 19.2%減。
    # 100×12×0.808 = 969.6 → 970円。
    assert public_pension_annual_yen(100, 61) == 970
    # 15円／月・60歳: 15×12×0.76 = 136.8 → 137円。
    assert public_pension_annual_yen(15, 60) == 137
    # 1円／月・60歳: 1×12×0.76 = 9.12 → 9円。
    assert public_pension_annual_yen(1, 60) == 9
    assert public_pension_annual_yen(0, 60) == 0
    assert public_pension_annual_yen(0, 75) == 0


@pytest.mark.property
@given(
    monthly=st.integers(min_value=0, max_value=1_000_000),
    start_age=st.integers(min_value=60, max_value=75),
)
def test_adjustment_property_bounds_and_monotonic(
        monthly, start_age):
    annual = public_pension_annual_yen(monthly, start_age)
    # 76%〜184%の範囲に収まり、開始年齢が遅いほど減らない。
    assert monthly * 12 * 0.76 - 1 <= annual
    assert annual <= monthly * 12 * 1.84 + 1
    if start_age < 75:
        assert annual <= public_pension_annual_yen(
            monthly, start_age + 1)


def _asset(**over):
    base = {
        "operating_yen": 0,
        "cash_yen": 0,
        "pension_assets_yen": 0,
        "monthly_contribution_yen": 0,
        "public_pension_monthly_yen": 100_000,
    }
    return {**base, **over}


def _assumptions(**over):
    base = {
        "start_age": 55,
        "yield_main_percent": 10.0,
        "yield_pension_percent": 10.0,
        "cash_reserve_yen": 0,
        "inflation_living_housing_percent": 10.0,
        "inflation_tax_percent": 10.0,
        "pension_start_age": 60,
        "contribution_end_age": 55,
    }
    return {**base, **over}


def test_simulate_adjusted_income_is_fixed_after_start():
    rows = simulate(_asset(), 0, [], 0, _assumptions())
    by_age = {r["age"]: r for r in rows}
    assert by_age[59]["pension_income_yen"] == 0
    # 60歳開始は76%で、運用利回り・上昇率を掛けず固定額。
    assert by_age[60]["pension_income_yen"] == 912_000
    assert by_age[65]["pension_income_yen"] == 912_000
    assert by_age[100]["pension_income_yen"] == 912_000


def test_simulate_deferred_income_at_75():
    rows = simulate(
        _asset(), 0, [], 0,
        _assumptions(pension_start_age=75))
    by_age = {r["age"]: r for r in rows}
    assert by_age[74]["pension_income_yen"] == 0
    assert by_age[75]["pension_income_yen"] == 2_208_000
    assert by_age[100]["pension_income_yen"] == 2_208_000


def _set_public_pension(client, monthly_yen):
    view = client.get("/api/v1/asset-items").json()
    pension = next(c for c in view["categories"]
                   if c["key"] == "pension")
    public = next(i for i in pension["items"]
                  if i["kind"] == "public_pension")
    r = client.put(f"/api/v1/asset-items/{public['id']}", json={
        "name": public["name"], "amount_yen": monthly_yen,
        "monthly_contribution_yen": None})
    assert r.status_code == 200, r.text


def _combo_payload(combo, **over):
    keys = (
        "name", "is_visible", "asset_state_id",
        "living_expense_state_id", "housing_expense_state_id",
        "tax_expense_state_id", "start_age", "yield_main_percent",
        "yield_pension_percent", "cash_reserve_yen",
        "inflation_living_housing_percent", "inflation_tax_percent",
        "pension_start_age", "contribution_end_age",
    )
    return {**{k: combo[k] for k in keys}, **over}


def test_table_rows_show_adjusted_pension_income(client):
    # 年次表の公的年金収入列は調整後の年間収入（Issue #887）。
    _set_public_pension(client, 100_000)
    view = client.get(API).json()
    combo = view["combinations"][0]
    for start_age, age, expected in (
            (60, 60, 912_000), (65, 65, 1_200_000),
            (75, 75, 2_208_000)):
        r = client.put(
            f"{COMBOS}/{combo['id']}",
            json=_combo_payload(
                combo, pension_start_age=start_age))
        assert r.status_code == 200, r.text
        rows = {row["age"]: row
                for row in r.json()["table_rows"]}
        assert rows[age]["pension_income_yen"] == expected
        combo = r.json()["combinations"][0]


def test_page_note_states_per_month_adjustment(client):
    r = client.get("/asset-trend-graph")
    assert r.status_code == 200, r.text
    html = r.text
    for note in (
            "繰上げは1か月あたり0.4%減額",
            "繰下げは1か月あたり0.7%増額",
            "65歳時点の受給見込額（円／月）に"
            "繰上げ・繰下げの調整を掛けた額を年間収入"):
        assert note in html


def test_assets_page_annual_conversion_is_at_65(client):
    _set_public_pension(client, 150_000)
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    # 年額換算は65歳時点の額であることが分かる表示にする。
    assert "65歳時点の受給見込額：年額換算" in r.text
    assert "1,800,000" in r.text
