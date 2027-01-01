"""Issue #1008: 年間収入の仕様テスト。

- 「資産と収入」画面の節「年間収入」。配当・分配金は必須で
  最上部に固定（名前変更・削除不可、年額）。任意項目は
  4タイプ（定期的／期間限定／将来開始／一度だけ）で末尾に追加。
  任意項目の定期的は毎月／毎年＋金額。
- 小計は1年目の年額（将来開始・一度だけは含めず、一度だけは
  別合計）。配当予想・分配金予想から取り込める（手取り前提で
  配当は税引き後）。
- 名前付き保存は資産とは独立。資産推移グラフの組み合わせで
  「年間収入」を選び、配当・分配金の上昇率（初期値0%）を
  前提に持つ。年次推移表は公的年金収入と年間収入を分ける。
"""
import pytest

from app.core.asset_trend import annual_income_yen, simulate

API = "/api/v1/income-items"
SAVED = "/api/v1/saved-income-states"
TREND = "/api/v1/asset-trend-graph"


def _view(client):
    r = client.get(API)
    assert r.status_code == 200, r.text
    return r.json()


def _fixed(view, kind):
    return next(i for i in view["items"] if i["kind"] == kind)


def _put(client, item, **over):
    payload = {
        "name": item["name"], "amount_yen": item["amount_yen"],
        "period": item["period"], "item_type": item["item_type"],
        "years": item["years"],
    }
    payload.update(over)
    return client.put(f"{API}/{item['id']}", json=payload)


def test_fixed_dividend_and_distribution_on_top(client):
    view = _view(client)
    assert [i["kind"] for i in view["items"]] == [
        "dividend", "distribution"]
    assert [i["name"] for i in view["items"]] == ["配当", "分配金"]
    for item in view["items"]:
        assert item["item_type"] == "periodic"
        assert item["period"] == "annual"
        assert item["amount_yen"] == 0
        assert item["deletable"] is False
        assert item["name_editable"] is False
    assert view["subtotal_annual_yen"] == 0
    assert view["once_total_yen"] == 0


def test_fixed_items_cannot_delete_or_rename(client):
    view = _view(client)
    div = _fixed(view, "dividend")
    r = client.delete(f"{API}/{div['id']}")
    assert r.status_code == 409, r.text
    r = _put(client, div, name="配当金")
    assert r.status_code == 422, r.text
    r = _put(client, div, amount_yen=120_000)
    assert r.status_code == 200, r.text
    assert r.json()["subtotal_annual_yen"] == 120_000


def test_custom_item_types_and_first_year_subtotal(client):
    view = _view(client)
    _put(client, _fixed(view, "dividend"), amount_yen=100_000)
    _put(client, _fixed(view, "distribution"), amount_yen=50_000)
    cases = [
        # (名前, タイプ, 年数, 毎月/毎年, 金額, 1年目年額)
        ("給与", "periodic", None, "monthly", 200_000, 2_400_000),
        ("家賃収入", "until", 5, "monthly", 50_000, 600_000),
        ("副業収入", "from", 3, "annual", 300_000, None),
        ("退職金", "once", 10, None, 5_000_000, None),
    ]
    for name, item_type, years, period, amount, _ in cases:
        r = client.post(API, json={})
        assert r.status_code == 201, r.text
        item = r.json()
        r = _put(client, item, name=name, item_type=item_type,
                 years=years, period=period, amount_yen=amount)
        assert r.status_code == 200, r.text
    view = _view(client)
    # 配当・分配金は常に最上部、任意項目は追加順に末尾
    assert [i["name"] for i in view["items"]] == [
        "配当", "分配金", "給与", "家賃収入", "副業収入", "退職金"]
    first = {i["name"]: i["first_year_amount_yen"]
             for i in view["items"]}
    assert first["給与"] == 2_400_000
    assert first["家賃収入"] == 600_000
    assert first["副業収入"] is None
    assert first["退職金"] is None
    assert view["subtotal_annual_yen"] == (
        100_000 + 50_000 + 2_400_000 + 600_000)
    assert view["once_total_yen"] == 5_000_000
    # 年ごとの合計（上昇率0）
    yearly = {y["year_index"]: y["amount_yen"]
              for y in view["yearly"]}
    assert yearly[1] == view["subtotal_annual_yen"]
    assert yearly[3] == yearly[1] + 300_000
    assert yearly[6] == yearly[3] - 600_000
    assert yearly[10] == yearly[6] + 5_000_000


def test_incomplete_custom_item_excluded_and_deletable(client):
    r = client.post(API, json={})
    item = r.json()
    view = _view(client)
    assert view["subtotal_annual_yen"] == 0
    assert view["items"][-1]["is_complete"] is False
    r = client.delete(f"{API}/{item['id']}")
    assert r.status_code == 204, r.text
    assert len(_view(client)["items"]) == 2


def test_import_forecast_values(client, db):
    # 保有株: 1株配当100円×1000株=100,000円（税引き前）。
    # 手取り前提のため税率20%で80,000円を取り込む。
    db.execute(
        "INSERT INTO stocks(code, name) VALUES ('9999', 'テスト')")
    db.execute(
        "INSERT INTO holdings(code, account_type, shares, avg_price)"
        " VALUES ('9999', '特定', 1000, 1000)")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date,"
        " dividend_forecast)"
        " VALUES ('9999', '2027-01-01', 100)")
    db.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES ('テスト投信', 'テスト証券', '特定', '受取',"
        " 10000, 10000, DATE '2027-01-01', 10000, 3000)")
    db.execute(
        "INSERT INTO settings(key, value) VALUES ('tax_rate', '0.2')"
        " ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value")
    db.commit()
    r = client.get(f"{API}/forecast-values")
    assert r.status_code == 200, r.text
    assert r.json() == {"dividend_yen": 80_000,
                        "distribution_yen": 36_000}
    r = client.post(f"{API}/import-dividend")
    assert r.status_code == 200, r.text
    assert _fixed(r.json(), "dividend")["amount_yen"] == 80_000
    r = client.post(f"{API}/import-distribution")
    assert r.status_code == 200, r.text
    assert _fixed(r.json(), "distribution")["amount_yen"] == 36_000
    # 取り込み後は手で直せる
    div = _fixed(_view(client), "dividend")
    r = _put(client, div, amount_yen=90_000)
    assert r.status_code == 200, r.text


def _saved_items(view):
    return [{
        "kind": i["kind"], "name": i["name"],
        "amount_yen": i["amount_yen"], "period": i["period"],
        "item_type": i["item_type"], "years": i["years"],
    } for i in view["items"]]


def test_saved_income_states_independent(client):
    view = _view(client)
    _put(client, _fixed(view, "dividend"), amount_yen=100_000)
    view = _view(client)
    r = client.post(SAVED, json={
        "name": "想定A", "items": _saved_items(view)})
    assert r.status_code == 201, r.text
    state = r.json()
    assert state["subtotal_annual_yen"] == 100_000
    # 同名は不可、「現在の年間収入」も不可
    r = client.post(SAVED, json={
        "name": "想定A", "items": _saved_items(view)})
    assert r.status_code == 409, r.text
    r = client.post(SAVED, json={
        "name": "現在の年間収入", "items": _saved_items(view)})
    assert r.status_code == 409, r.text
    # 現在の年間収入を変えても保存済みは変わらない
    div = _fixed(_view(client), "dividend")
    _put(client, div, amount_yen=200_000)
    r = client.get(f"{SAVED}/{state['id']}")
    assert r.json()["subtotal_annual_yen"] == 100_000
    # 上書きと削除
    items = _saved_items(_view(client))
    r = client.put(f"{SAVED}/{state['id']}", json={"items": items})
    assert r.status_code == 200, r.text
    assert r.json()["subtotal_annual_yen"] == 200_000
    r = client.delete(f"{SAVED}/{state['id']}")
    assert r.status_code == 204, r.text
    assert client.get(SAVED).json() == []


def test_saved_income_requires_fixed_items(client):
    view = _view(client)
    items = [i for i in _saved_items(view)
             if i["kind"] != "dividend"]
    r = client.post(SAVED, json={"name": "不足", "items": items})
    assert r.status_code == 422, r.text


def test_annual_income_expansion_and_growth():
    items = [
        {"kind": "dividend", "name": "配当",
         "item_type": "periodic", "years": None,
         "period": "annual", "amount_yen": 100_000},
        {"kind": "distribution", "name": "分配金",
         "item_type": "periodic", "years": None,
         "period": "annual", "amount_yen": 50_000},
        {"kind": "custom", "name": "給与",
         "item_type": "until", "years": 2,
         "period": "monthly", "amount_yen": 100_000},
        {"kind": "custom", "name": "未完成", "item_type": None,
         "years": None, "period": None, "amount_yen": None},
    ]
    assert annual_income_yen(items, 1, 10.0, 0.0) == pytest.approx(
        100_000 + 50_000 + 1_200_000)
    # 2年目: 配当だけ10%増、給与は2年目まで
    assert annual_income_yen(items, 2, 10.0, 0.0) == pytest.approx(
        110_000 + 50_000 + 1_200_000)
    assert annual_income_yen(items, 3, 10.0, 20.0) == pytest.approx(
        121_000 + 72_000)


def test_simulate_includes_annual_income_separately():
    asset = {
        "operating_yen": 10_000_000, "cash_yen": 0,
        "pension_assets_yen": 0, "monthly_contribution_yen": 0,
        "public_pension_monthly_yen": 100_000,
    }
    assumptions = {
        "start_age": 64, "yield_main_percent": 0.0,
        "yield_pension_percent": 0.0, "cash_reserve_yen": 0,
        "inflation_living_housing_percent": 0.0,
        "inflation_tax_percent": 0.0, "pension_start_age": 65,
        "contribution_end_age": 60,
        "dividend_growth_percent": 0.0,
        "distribution_growth_percent": 0.0,
    }
    income = [{
        "kind": "dividend", "name": "配当",
        "item_type": "periodic", "years": None,
        "period": "annual", "amount_yen": 600_000,
    }]
    rows = simulate(asset, 1_000_000, [], 0, assumptions,
                    income_items=income)
    by_age = {r["age"]: r for r in rows}
    assert by_age[64]["annual_income_yen"] == pytest.approx(600_000)
    assert by_age[64]["pension_income_yen"] == 0
    # 64歳: 出費100万-年間収入60万=40万減
    assert by_age[65]["total_yen"] == pytest.approx(9_600_000)
    assert by_age[65]["pension_income_yen"] == pytest.approx(
        1_200_000)
    # 65歳: 出費100万-年金120万-年間収入60万=80万増
    assert by_age[66]["total_yen"] == pytest.approx(10_400_000)


def test_trend_combination_income_selection_and_growth(client):
    view = _view(client)
    _put(client, _fixed(view, "dividend"), amount_yen=600_000)
    r = client.get(TREND)
    assert r.status_code == 200, r.text
    trend = r.json()
    combo = trend["combinations"][0]
    assert combo["income_state_id"] is None
    assert combo["dividend_growth_percent"] == 0
    assert combo["distribution_growth_percent"] == 0
    assert trend["options"]["income"] == []
    # 年次表に年間収入が公的年金収入と分かれて出る
    row = trend["table_rows"][0]
    assert row["annual_income_yen"] == pytest.approx(600_000)
    assert "pension_income_yen" in row
    # 保存済み年間収入を選べる。削除されたら現在の年間収入へ戻る
    items = _saved_items(_view(client))
    state = client.post(SAVED, json={
        "name": "想定B", "items": items}).json()
    keys = (
        "name", "is_visible", "asset_state_id",
        "living_expense_state_id", "housing_expense_state_id",
        "tax_expense_state_id", "income_state_id", "start_age",
        "yield_main_percent", "yield_pension_percent",
        "cash_reserve_yen", "inflation_living_housing_percent",
        "inflation_tax_percent", "pension_start_age",
        "contribution_end_age", "dividend_growth_percent",
        "distribution_growth_percent",
    )
    payload = {k: combo[k] for k in keys}
    payload["income_state_id"] = state["id"]
    payload["dividend_growth_percent"] = 2.0
    r = client.put(
        f"/api/v1/asset-trend-combinations/{combo['id']}",
        json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["combinations"][0][
        "dividend_growth_percent"] == 2.0
    client.delete(f"{SAVED}/{state['id']}")
    trend = client.get(TREND).json()
    assert trend["combinations"][0]["income_state_id"] is None
    assert any("現在の年間収入" in n for n in trend["notices"])


def test_assets_page_has_income_section(client):
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    html = r.text
    assert "年間収入" in html
    assert "配当予想から取り込む" in html
    assert "分配金予想から取り込む" in html
    assert "保存した年間収入" in html
    assert "年ごとの年間収入" in html
    # 二重に数える危険の注意は「？」の説明に含める
    assert "二重" in html
    # モックのダミー注記は入れない
    assert "年2.0％" not in html
    assert "年0.5％" not in html


def test_trend_page_has_income_fields(client):
    r = client.get("/asset-trend-graph")
    assert r.status_code == 200, r.text
    html = r.text
    assert "年間収入" in html
    assert "配当の上昇率" in html
    assert "分配金の上昇率" in html
    assert "公的年金収入" in html


def test_income_partial_and_missing_saved_state(client):
    r = client.get("/assets/income")
    assert r.status_code == 200, r.text
    assert "配当" in r.text
    r = client.get("/assets/income?saved_state_id=999999")
    assert r.status_code == 404, r.text
    r = client.get(f"{SAVED}/999999")
    assert r.status_code == 404, r.text
    r = client.put(f"{API}/999999", json={
        "name": "x", "amount_yen": 1, "period": "annual",
        "item_type": "periodic", "years": None})
    assert r.status_code == 404, r.text
    r = client.delete(f"{API}/999999")
    assert r.status_code == 404, r.text
