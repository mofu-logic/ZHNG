"""Issue #1010: 年ごとの年間収入グラフの積み上げ系列。

- 配当・分配金は別々の系列とし、任意項目は「その他」にまとめる。
- 上昇率は配当・分配金それぞれにだけ掛け、その他には掛けない。
- 系列の合計は従来の年ごとの年間収入の合計と一致する。
- 画面には配当・分配金・その他の凡例を置く（その他は任意項目が
  あるときだけ表示する形を JS が切り替える）。
"""
from app.config import INDUSTRY_PALETTE
from app.core.incomes import yearly_totals

API = "/api/v1/income-items"


def _item(kind, name, amount, period="annual",
          item_type="periodic", years=None):
    return {
        "kind": kind, "name": name, "amount_yen": amount,
        "period": period, "item_type": item_type, "years": years,
    }


def _items():
    return [
        _item("dividend", "配当", 100_000),
        _item("distribution", "分配金", 50_000),
        _item("custom", "給与", 200_000, period="monthly"),
        _item("custom", "家賃収入", 50_000, period="monthly",
              item_type="until", years=5),
        _item("custom", "副業収入", 300_000,
              item_type="from", years=3),
        _item("custom", "退職金", 5_000_000,
              period=None, item_type="once", years=10),
    ]


def test_yearly_breakdown_without_growth():
    yearly = yearly_totals(_items())
    by_year = {y["year_index"]: y for y in yearly}
    # 1年目: 配当10万・分配金5万・その他（給与240万＋家賃60万）
    assert by_year[1]["dividend_yen"] == 100_000
    assert by_year[1]["distribution_yen"] == 50_000
    assert by_year[1]["other_yen"] == 3_000_000
    assert by_year[1]["amount_yen"] == 3_150_000
    # 3年目: 副業30万がその他に加わる
    assert by_year[3]["other_yen"] == 3_300_000
    # 6年目: 家賃収入が終わる
    assert by_year[6]["other_yen"] == 2_700_000
    # 10年目: 退職金500万がその他に入る
    assert by_year[10]["other_yen"] == 7_700_000
    # どの年も内訳の合計が年ごとの合計と一致する
    for y in yearly:
        assert y["amount_yen"] == (
            y["dividend_yen"] + y["distribution_yen"]
            + y["other_yen"])


def test_yearly_breakdown_growth_applies_per_fixed_kind():
    yearly = yearly_totals(
        _items(),
        dividend_growth_percent=10,
        distribution_growth_percent=20)
    by_year = {y["year_index"]: y for y in yearly}
    # 1年目は上昇率を掛けない
    assert by_year[1]["dividend_yen"] == 100_000
    assert by_year[1]["distribution_yen"] == 50_000
    # 2年目: 配当×1.1・分配金×1.2・その他は据え置き
    assert by_year[2]["dividend_yen"] == 110_000
    assert by_year[2]["distribution_yen"] == 60_000
    assert by_year[2]["other_yen"] == by_year[1]["other_yen"]
    assert by_year[2]["amount_yen"] == (
        110_000 + 60_000 + by_year[1]["other_yen"])
    # 3年目: 配当×1.1^2・分配金×1.2^2
    assert by_year[3]["dividend_yen"] == 121_000
    assert by_year[3]["distribution_yen"] == 72_000


def test_yearly_breakdown_only_fixed_items_has_no_other():
    yearly = yearly_totals(_items()[:2])
    assert len(yearly) == 30
    for y in yearly:
        assert y["other_yen"] == 0
        assert y["amount_yen"] == 150_000


def test_yearly_breakdown_incomplete_custom_item_excluded():
    items = _items()[:2] + [
        _item("custom", "", None, period=None, item_type=None)]
    yearly = yearly_totals(items)
    assert all(y["other_yen"] == 0 for y in yearly)


def test_income_view_yearly_has_breakdown(client):
    view = client.get(API).json()
    for item, amount in zip(view["items"], (100_000, 50_000)):
        r = client.put(f"{API}/{item['id']}", json={
            "name": item["name"], "amount_yen": amount,
            "period": "annual", "item_type": "periodic",
            "years": None})
        assert r.status_code == 200, r.text
    r = client.post(API, json={})
    assert r.status_code == 201, r.text
    custom = r.json()
    r = client.put(f"{API}/{custom['id']}", json={
        "name": "給与", "amount_yen": 200_000,
        "period": "monthly", "item_type": "periodic",
        "years": None})
    assert r.status_code == 200, r.text
    yearly = client.get(API).json()["yearly"]
    assert yearly[0]["dividend_yen"] == 100_000
    assert yearly[0]["distribution_yen"] == 50_000
    assert yearly[0]["other_yen"] == 2_400_000
    assert yearly[0]["amount_yen"] == 2_550_000


def test_assets_page_stacked_chart_legend_and_colors(client):
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    html = r.text
    # 凡例（配当・分配金・その他）と積み上げの説明
    assert 'id="income-chart-legend"' in html
    assert 'id="income-legend-other"' in html
    assert "配当と分配金を積み上げ" in html
    # 色は chart-palette から渡す（配当=青・分配金=緑・その他=灰）
    assert INDUSTRY_PALETTE[2] in html
    assert INDUSTRY_PALETTE[5] in html
    assert INDUSTRY_PALETTE[9] in html
    # 系列ラベルと積み上げ指定が JS にある
    assert "label: '配当'" in html
    assert "label: '分配金'" in html
    assert "label: 'その他'" in html
    assert "stacked: true" in html
