"""Issue #860: 資産推移グラフ画面の仕様テスト。

仕様は Issue #860（モック合意、確認点1〜7は推奨、カードB）が正。
- この画面で資産／生活費／住居費・個別費用／税・社会保険の
  保存済み（または現在の○○）を組み合わせごとに選ぶ。最大5つ、
  全部非表示にはできない。追加は編集中の複製。
- 前提は組み合わせごとにDBへ保存し、再読み込みをまたいで残る。
- 計算はモックどおり（100歳まで固定、上昇率2区分、運用利回り
  2区分と維持する現金枠、65歳で年金資産を組み入れ、公的年金は
  収入、掛け金は終了年齢まで、住居費・個別費用はタイプと年数で
  展開し未完成行は含めない）。
- 保存済みは参照のまま（上書きが反映され、削除されたら
  「現在の○○」に戻して知らせる）。
"""
import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.core.asset_trend import housing_expense_yen, simulate

API = "/api/v1/asset-trend-graph"
COMBOS = "/api/v1/asset-trend-combinations"


def _asset(**over):
    base = {
        "operating_yen": 8_000_000,
        "cash_yen": 2_000_000,
        "pension_assets_yen": 2_000_000,
        "monthly_contribution_yen": 10_000,
        "public_pension_monthly_yen": 100_000,
    }
    return {**base, **over}


def _assumptions(**over):
    base = {
        "start_age": 64,
        "yield_main_percent": 10.0,
        "yield_pension_percent": 10.0,
        "cash_reserve_yen": 3_000_000,
        "inflation_living_housing_percent": 0.0,
        "inflation_tax_percent": 0.0,
        "pension_start_age": 65,
        "contribution_end_age": 65,
    }
    return {**base, **over}


def test_simulate_matches_mock_calculation():
    rows = simulate(_asset(), 1_000_000, [], 500_000, _assumptions())
    by_age = {r["age"]: r for r in rows}
    assert rows[0]["age"] == 64
    assert rows[-1]["age"] == 100
    assert by_age[64]["total_yen"] == pytest.approx(12_000_000)
    assert by_age[64]["expense_yen"] == pytest.approx(1_500_000)
    assert by_age[64]["pension_income_yen"] == 0
    # 64歳の1年: 出費150万を引く、掛け金12万は年金資産へ、
    # 利回りは（850万-300万）×10%と年金資産212万×10%。
    # 65歳で年金資産233.2万を組み入れる。
    assert by_age[65]["total_yen"] == pytest.approx(11_382_000)
    assert by_age[65]["pension_income_yen"] == pytest.approx(1_200_000)
    # 65歳の1年: 純出費30万、掛け金12万は組み入れ後の側へ、
    # 利回りは（1,120.2万-300万）×10%。
    assert by_age[66]["total_yen"] == pytest.approx(12_022_200)


def test_simulate_no_yield_at_or_below_cash_reserve():
    rows = simulate(
        _asset(operating_yen=2_000_000, cash_yen=0,
               pension_assets_yen=0, monthly_contribution_yen=0,
               public_pension_monthly_yen=0),
        0, [], 0,
        _assumptions(start_age=55, contribution_end_age=55))
    # 維持する現金枠300万円以下では運用益を付けない（不足分にも
    # 利回りを掛けない）ので残高は変わらない。
    assert all(r["total_yen"] == pytest.approx(2_000_000)
               for r in rows)


def test_simulate_continues_below_zero_until_100():
    rows = simulate(
        _asset(operating_yen=1_000_000, cash_yen=0,
               pension_assets_yen=0, monthly_contribution_yen=0,
               public_pension_monthly_yen=0),
        1_000_000, [], 0,
        _assumptions(start_age=98, yield_main_percent=0.0,
                     yield_pension_percent=0.0, cash_reserve_yen=0,
                     contribution_end_age=98))
    assert [r["total_yen"] for r in rows] == [
        pytest.approx(1_000_000), pytest.approx(0),
        pytest.approx(-1_000_000)]


def test_housing_expense_expands_by_type_and_skips_incomplete():
    items = [
        {"name": "家賃", "item_type": "until", "years": 2,
         "amount_yen": 60_000, "period": "monthly"},
        {"name": "修繕", "item_type": "from", "years": 3,
         "amount_yen": 120_000, "period": "annual"},
        {"name": "買い替え", "item_type": "periodic", "years": 2,
         "amount_yen": 200_000, "period": None},
        {"name": "購入", "item_type": "once", "years": 3,
         "amount_yen": 5_000_000, "period": None},
        # 未完成行（項目名・毎月／毎年の不足）は含めない。
        {"name": "", "item_type": "until", "years": 5,
         "amount_yen": 99_000, "period": "monthly"},
        {"name": "未完成", "item_type": "until", "years": 5,
         "amount_yen": 99_000, "period": None},
        {"name": "未完成2", "item_type": None, "years": None,
         "amount_yen": None, "period": None},
    ]
    assert housing_expense_yen(items, 1) == 720_000
    assert housing_expense_yen(items, 2) == 720_000 + 200_000
    assert housing_expense_yen(items, 3) == 120_000 + 5_000_000
    assert housing_expense_yen(items, 4) == 120_000 + 200_000


def test_simulate_inflation_two_groups_including_once():
    housing = [{"name": "購入", "item_type": "once", "years": 2,
                "amount_yen": 1_000_000, "period": None}]
    rows = simulate(
        _asset(), 1_000_000, housing, 500_000,
        _assumptions(start_age=55,
                     inflation_living_housing_percent=10.0,
                     inflation_tax_percent=20.0))
    # 2年目: (生活費100万+一度だけ100万)×1.1 + 税50万×1.2
    assert rows[1]["expense_yen"] == pytest.approx(2_800_000)


def _view(client):
    r = client.get(API)
    assert r.status_code == 200, r.text
    return r.json()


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


def test_initial_combinations_are_mock_defaults(client):
    view = _view(client)
    combos = view["combinations"]
    assert [c["name"] for c in combos] == ["組み合わせ1", "組み合わせ2"]
    assert view["editing_combination_id"] == combos[0]["id"]
    assert all(c["is_visible"] for c in combos)
    assert all(c["asset_state_id"] is None for c in combos)
    assert combos[0]["yield_main_percent"] == 3.0
    assert combos[0]["yield_pension_percent"] == 2.0
    assert combos[1]["yield_main_percent"] == 0.5
    assert combos[1]["yield_pension_percent"] == 0.5
    for combo in combos:
        assert combo["start_age"] == 55
        assert combo["cash_reserve_yen"] == 3_000_000
        assert combo["inflation_living_housing_percent"] == 1.0
        assert combo["inflation_tax_percent"] == 0.5
        assert combo["pension_start_age"] == 65
        assert combo["contribution_end_age"] == 60
    assert view["notices"] == []
    assert [s["name"] for s in view["series"]] == [
        "組み合わせ1", "組み合わせ2"]
    assert "現在の資産" in view["series"][0]["label"]
    assert "運用利回り 年率3.0%" in view["series"][0]["label"]
    assert [k["label"] for k in view["kpis"]] == [
        "開始時総資産", "65歳時点の総資産", "100歳時点の総資産",
        "資産が尽きる年齢"]
    assert view["kpis"][0]["sub"] == "公的年金は含みません"
    assert len(view["kpis"][0]["lines"]) == 2
    ages = [r["age"] for r in view["table_rows"]]
    assert ages == [55, 60, 65, 70, 75, 80, 85, 90, 95, 100]
    assert view["table_rows"][0]["year_index"] == 1
    # 初回だけ用意し、開き直しても増えない。
    assert len(_view(client)["combinations"]) == 2


def test_update_and_editing_switch_persist(client):
    view = _view(client)
    combo = view["combinations"][1]
    r = client.put(f"{COMBOS}/{combo['id']}", json=_combo_payload(
        combo, name="低利回り", start_age=60,
        yield_main_percent=1.5, cash_reserve_yen=5_000_000))
    assert r.status_code == 200, r.text
    r = client.put(f"{API}/editing",
                   json={"combination_id": combo["id"]})
    assert r.status_code == 200, r.text
    view = _view(client)
    assert view["editing_combination_id"] == combo["id"]
    updated = view["combinations"][1]
    assert updated["name"] == "低利回り"
    assert updated["start_age"] == 60
    assert updated["yield_main_percent"] == 1.5
    assert updated["cash_reserve_yen"] == 5_000_000
    assert view["editing_rows"][0]["age"] == 60


def test_add_duplicate_max_five_and_delete_min_one(client):
    view = _view(client)
    source = view["combinations"][0]
    for _ in range(3):
        r = client.post(COMBOS, json={
            "source_combination_id": source["id"]})
        assert r.status_code == 201, r.text
        view = r.json()
    assert len(view["combinations"]) == 5
    # 追加は複製で、追加したものが編集中になる。
    assert view["editing_combination_id"] == \
        view["combinations"][-1]["id"]
    assert view["combinations"][-1]["yield_main_percent"] == 3.0
    r = client.post(COMBOS, json={
        "source_combination_id": source["id"]})
    assert r.status_code == 409, r.text
    assert "最大5つ" in r.json()["detail"]
    for combo in list(view["combinations"][1:]):
        r = client.delete(f"{COMBOS}/{combo['id']}")
        assert r.status_code == 200, r.text
        view = r.json()
    assert len(view["combinations"]) == 1
    assert view["combinations"][0]["is_visible"] is True
    r = client.delete(f"{COMBOS}/{view['combinations'][0]['id']}")
    assert r.status_code == 409, r.text
    assert "1つ" in r.json()["detail"]


def test_cannot_hide_all_combinations(client):
    view = _view(client)
    first, second = view["combinations"]
    r = client.put(f"{COMBOS}/{first['id']}",
                   json=_combo_payload(first, is_visible=False))
    assert r.status_code == 200, r.text
    view = r.json()
    assert [s["name"] for s in view["series"]] == ["組み合わせ2"]
    second = view["combinations"][1]
    r = client.put(f"{COMBOS}/{second['id']}",
                   json=_combo_payload(second, is_visible=False))
    assert r.status_code == 422, r.text
    assert "表示" in r.json()["detail"]
    assert _view(client)["combinations"][1]["is_visible"] is True


def test_validation_ranges_and_unknown_saved_state(client):
    view = _view(client)
    combo = view["combinations"][0]
    for over in ({"name": "  "}, {"name": "あ" * 31},
                 {"start_age": 19}, {"start_age": 100},
                 {"yield_main_percent": 20.1},
                 {"yield_pension_percent": -10.1},
                 {"cash_reserve_yen": -1},
                 {"inflation_living_housing_percent": 20.1},
                 {"inflation_tax_percent": -5.1},
                 {"pension_start_age": 59},
                 {"pension_start_age": 76},
                 {"contribution_end_age": 19},
                 {"contribution_end_age": 101}):
        r = client.put(f"{COMBOS}/{combo['id']}",
                       json=_combo_payload(combo, **over))
        assert r.status_code == 422, (over, r.text)
    r = client.put(f"{COMBOS}/{combo['id']}", json=_combo_payload(
        combo, asset_state_id=999999))
    assert r.status_code == 422, r.text
    assert "現在の資産" in r.json()["detail"]
    r = client.put(f"{COMBOS}/999999",
                   json=_combo_payload(combo))
    assert r.status_code == 404, r.text
    r = client.put(f"{API}/editing", json={"combination_id": 999999})
    assert r.status_code == 404, r.text


def _saved_asset(client, name="退職時", operating=40_000_000):
    r = client.post("/api/v1/saved-asset-states", json={
        "name": name,
        "items": [
            {"category": "investing", "kind": "stock", "name": "株",
             "amount_yen": operating,
             "monthly_contribution_yen": None},
            {"category": "pension", "kind": "public_pension",
             "name": "公的年金", "amount_yen": 150_000,
             "monthly_contribution_yen": None},
            {"category": "pension", "kind": "ideco", "name": "iDeCo",
             "amount_yen": 7_000_000,
             "monthly_contribution_yen": 23_000},
        ]})
    assert r.status_code == 201, r.text
    return r.json()


def _saved_expense(client, category, name, items):
    r = client.post("/api/v1/saved-expense-states", json={
        "category": category, "name": name, "items": items})
    assert r.status_code == 201, r.text
    return r.json()


def test_saved_selection_reflects_overwrite_and_falls_back(client):
    asset = _saved_asset(client)
    living = _saved_expense(client, "living_expenses", "節約", [{
        "kind": "custom", "name": "食費", "amount_yen": 100_000,
        "period": "monthly", "item_type": None, "years": None}])
    view = _view(client)
    assert [o["name"] for o in view["options"]["asset"]] == ["退職時"]
    assert [o["name"] for o in
            view["options"]["living_expenses"]] == ["節約"]
    combo = view["combinations"][0]
    r = client.put(f"{COMBOS}/{combo['id']}", json=_combo_payload(
        combo, asset_state_id=asset["id"],
        living_expense_state_id=living["id"],
        yield_main_percent=0.0, yield_pension_percent=0.0,
        inflation_living_housing_percent=0.0,
        inflation_tax_percent=0.0))
    assert r.status_code == 200, r.text
    view = r.json()
    start = view["kpis"][0]["lines"][0]["value"]
    assert start == pytest.approx(47_000_000)
    assert view["table_rows"][0]["expense_yen"] == \
        pytest.approx(1_200_000)

    # 上書き保存されたら次回表示で新しい内容が反映される（参照）。
    r = client.put(f"/api/v1/saved-asset-states/{asset['id']}",
                   json={"items": [
                       {"category": "investing", "kind": "stock",
                        "name": "株", "amount_yen": 10_000_000,
                        "monthly_contribution_yen": None}]})
    assert r.status_code == 200, r.text
    view = _view(client)
    assert view["kpis"][0]["lines"][0]["value"] == \
        pytest.approx(10_000_000)

    # 削除されたら「現在の○○」に戻して知らせる。知らせは1回だけ。
    r = client.delete(f"/api/v1/saved-asset-states/{asset['id']}")
    assert r.status_code == 204, r.text
    view = _view(client)
    assert view["combinations"][0]["asset_state_id"] is None
    assert len(view["notices"]) == 1
    assert "現在の資産" in view["notices"][0]
    assert "組み合わせ1" in view["notices"][0]
    assert _view(client)["notices"] == []


def test_expense_saved_state_wrong_category_is_rejected(client):
    living = _saved_expense(client, "living_expenses", "節約", [])
    view = _view(client)
    combo = view["combinations"][0]
    r = client.put(f"{COMBOS}/{combo['id']}", json=_combo_payload(
        combo, tax_expense_state_id=living["id"]))
    assert r.status_code == 422, r.text
    assert "現在の税・社会保険" in r.json()["detail"]


def test_page_menu_notes_and_no_mock_text(client):
    r = client.get("/asset-trend-graph")
    assert r.status_code == 200, r.text
    html = r.text
    assert "<title>FIRE資産管理 - 資産推移グラフ</title>" in html
    assert html.index('href="/expenses"') < \
        html.index('href="/asset-trend-graph"') < \
        html.index('href="/settings"')
    assert "資産推移グラフ" in html
    assert "保存した資産と費用と年間収入の組み合わせから、100歳までの" \
        "総資産の推移を描きます。" in html
    assert "グラフに表示：" in html
    # 短縮ラベル（#893、属性行）。旧文言のラベルが残っていないこと。
    for label in (
            "編集対象",
            "利回り（運用・現金）",
            "利回り（年金）",
            "生活・住居・個別費用の上昇率",
            "税・社会保険の上昇率",
            "公的年金の受給開始",
            "確定拠出・iDeCo終了年齢"):
        assert f">{label}</label>" in html
    for label in (
            "編集する組み合わせ",
            "運用利回り（運用資産・現金資産）",
            "運用利回り（年金資産）",
            "生活費・住居費・個別費用の上昇率",
            "公的年金の受給開始年齢",
            "確定拠出年金・iDeCoの掛け金の終了年齢"):
        assert f">{label}</label>" not in html
    # 属性見出し5件（#893）。
    for head in ("組み合わせ", "使う保存", "運用", "費用", "年金"):
        assert f'class="attr-head">{head}</div>' in html
    for note in (
            "試算は100歳まで固定で、資産がマイナスになっても"
            "止めずに計算を続けます。",
            "住居費・個別費用の一度だけの費用にも",
            "「維持する現金枠」は運用利回りの対象外で",
            "公的年金は資産に含めず、受給開始年齢から、",
            "繰上げは1か月あたり0.4%減額",
            "繰下げは1か月あたり0.7%増額"):
        assert note in html
    # 属性行（#893）では「試算の前提」見出しは置かず、
    # 属性見出し（運用／費用／年金）で分ける。
    assert "<h3>試算の前提</h3>" not in html
    assert "編集中の組み合わせだけの前提です" not in html
    assert "モック" not in html
    assert "確認点" not in html
    assert "（グラフに表示中）" not in html
    assert "（編集中）" not in html


def test_current_public_pension_monthly_times_twelve(client):
    # 現在の資産の公的年金（円／月）は、65歳開始では調整なしで
    # 12倍して年間収入にする（Issue #865・#887）。
    # 年次表は年額表示のまま。
    view = client.get("/api/v1/asset-items").json()
    pension = next(c for c in view["categories"]
                   if c["key"] == "pension")
    public = next(i for i in pension["items"]
                  if i["kind"] == "public_pension")
    r = client.put(f"/api/v1/asset-items/{public['id']}", json={
        "name": public["name"], "amount_yen": 150_000,
        "monthly_contribution_yen": None})
    assert r.status_code == 200, r.text
    rows = {row["age"]: row
            for row in _view(client)["table_rows"]}
    assert rows[60]["pension_income_yen"] == 0
    assert rows[65]["pension_income_yen"] == \
        pytest.approx(1_800_000)


@pytest.mark.property
@given(
    start_age=st.integers(min_value=20, max_value=99),
    operating=st.integers(min_value=0, max_value=100_000_000),
    cash=st.integers(min_value=0, max_value=100_000_000),
    pension_assets=st.integers(min_value=0, max_value=100_000_000),
)
def test_simulate_property_rows_cover_start_to_100(
        start_age, operating, cash, pension_assets):
    rows = simulate(
        _asset(operating_yen=operating, cash_yen=cash,
               pension_assets_yen=pension_assets),
        0, [], 0, _assumptions(start_age=start_age))
    assert len(rows) == 101 - start_age
    assert rows[0]["age"] == start_age
    assert rows[-1]["age"] == 100
    assert rows[0]["total_yen"] == pytest.approx(
        operating + cash + pension_assets)
    assert [r["year_index"] for r in rows] == list(
        range(1, len(rows) + 1))
