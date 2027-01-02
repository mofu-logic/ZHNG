"""Issue #856: 費用画面の分類ごとの名前付き保存の仕様テスト。

仕様は Issue #856（モック合意）が正。要点:
- 生活費／住居費・個別費用／税・社会保険で独立に名前付き保存でき、
  保存名の重複は分類の中でだけ不可（「現在の○○」も使えない）。
- 保存済みは項目を丸ごと複製する（住居費・個別費用はタイプ・
  年数・金額・毎月／毎年も保持）。対象日は持たず保存日時は内部のみ。
- 上書き保存・削除は保存済みだけに効き、現在の費用は壊れない。
- 完成した行だけ保存できる。未完成行（項目名・タイプ・年数・
  金額・毎月／毎年の不足）は API でも拒否する。
- 必須項目の縛りは入れない。項目が1つも無い状態や、初期項目を
  欠く状態でも保存できる（対象の見極めは種別・分類で行う）。
"""
from pathlib import Path

LIVING = "living_expenses"
HOUSING = "housing_individual"
TAX = "tax_social_insurance"


def _living_items(amount=60000):
    return [{
        "kind": "custom", "name": "食費", "amount_yen": amount,
        "period": "monthly", "item_type": None, "years": None,
    }]


def _housing_items():
    return [
        {"kind": "custom", "name": "家賃", "amount_yen": 80000,
         "period": "monthly", "item_type": "until", "years": 5},
        {"kind": "custom", "name": "冷蔵庫の買い替え",
         "amount_yen": 200000, "period": None,
         "item_type": "periodic", "years": 10},
        {"kind": "custom", "name": "旅行", "amount_yen": 300000,
         "period": None, "item_type": "periodic", "years": 1},
        {"kind": "custom", "name": "不動産購入", "amount_yen": 1000000,
         "period": None, "item_type": "once", "years": 3},
    ]


def _create(client, category=LIVING, name="節約", items=None):
    if items is None:
        items = _living_items()
    return client.post("/api/v1/saved-expense-states", json={
        "category": category, "name": name, "items": items})


def test_create_list_and_get_saved_state(client):
    r = _create(client)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["category"] == LIVING
    assert created["name"] == "節約"
    assert created["saved_at"]
    assert created["subtotal_annual_yen"] == 720000
    assert created["once_total_yen"] == 0
    assert created["items"][0]["name"] == "食費"
    assert created["items"][0]["annual_amount_yen"] == 720000
    assert created["items"][0]["is_complete"] is True

    r = client.get("/api/v1/saved-expense-states",
                   params={"category": LIVING})
    assert r.status_code == 200, r.text
    assert [s["name"] for s in r.json()] == ["節約"]
    assert r.json()[0]["category"] == LIVING
    r = client.get("/api/v1/saved-expense-states",
                   params={"category": TAX})
    assert r.json() == []

    r = client.get(f"/api/v1/saved-expense-states/{created['id']}")
    assert r.status_code == 200, r.text
    assert r.json()["subtotal_annual_yen"] == 720000
    # 現在の費用は変わっていない
    view = client.get("/api/v1/expense-items").json()
    assert view["total_annual_yen"] == 0


def test_same_name_allowed_in_other_category(client):
    assert _create(client).status_code == 201
    # 同じ分類では重複不可で理由を示す
    r = _create(client)
    assert r.status_code == 409, r.text
    assert "同じ名前では保存できません" in r.json()["detail"]
    # 別の分類には同じ名前を付けられる
    r = _create(client, category=TAX, items=[])
    assert r.status_code == 201, r.text
    # 「現在の○○」はその分類では使えない
    r = _create(client, name="現在の生活費")
    assert r.status_code == 409, r.text
    assert "同じ名前では保存できません" in r.json()["detail"]
    r = _create(client, category=HOUSING, name="現在の住居費・個別費用",
                items=[])
    assert r.status_code == 409, r.text
    r = _create(client, name="  ")
    assert r.status_code == 422, r.text


def test_housing_items_keep_type_years_and_period(client):
    r = _create(client, category=HOUSING, name="賃貸",
                items=_housing_items())
    assert r.status_code == 201, r.text
    created = r.json()
    # 1年目: 家賃 80,000×12 + 旅行 300,000。冷蔵庫・一度だけは含めない
    assert created["subtotal_annual_yen"] == 1260000
    assert created["once_total_yen"] == 1000000
    by_name = {i["name"]: i for i in created["items"]}
    assert by_name["家賃"]["item_type"] == "until"
    assert by_name["家賃"]["years"] == 5
    assert by_name["家賃"]["period"] == "monthly"
    assert by_name["冷蔵庫の買い替え"]["item_type"] == "periodic"
    assert by_name["冷蔵庫の買い替え"]["years"] == 10
    assert by_name["冷蔵庫の買い替え"]["first_year_amount_yen"] is None
    assert by_name["不動産購入"]["item_type"] == "once"


def test_incomplete_housing_items_are_rejected(client):
    base = _housing_items()[0]
    for patch in ({"name": ""}, {"item_type": None}, {"years": None},
                  {"amount_yen": None}, {"period": None}):
        item = {**base, **patch}
        r = _create(client, category=HOUSING, name="未完成",
                    items=[item])
        assert r.status_code == 422, (patch, r.text)
    # 生活費・税・社会保険でも項目名・金額・単位の不足は保存できない
    for patch in ({"name": ""}, {"amount_yen": None},
                  {"period": None}):
        item = {**_living_items()[0], **patch}
        r = _create(client, name="未完成", items=[item])
        assert r.status_code == 422, (patch, r.text)
    # 拒否された保存は残らない
    assert client.get("/api/v1/saved-expense-states").json() == []


def test_no_required_items(client):
    # 項目が1つも無い状態でも保存できる
    for category in (LIVING, HOUSING, TAX):
        r = _create(client, category=category, name="空", items=[])
        assert r.status_code == 201, r.text
        assert r.json()["subtotal_annual_yen"] == 0
    # 税・社会保険の初期項目を欠く状態でも保存できる
    r = _create(client, category=TAX, name="一部だけ", items=[{
        "kind": "health_insurance", "name": "健康保険",
        "amount_yen": 300000, "period": "annual",
        "item_type": None, "years": None}])
    assert r.status_code == 201, r.text
    assert r.json()["items"][0]["period_editable"] is False


def test_kind_and_category_mismatch_are_rejected(client):
    # 初期項目の種別は税・社会保険以外には置けない
    r = _create(client, items=[{
        "kind": "pension_premium", "name": "年金保険料",
        "amount_yen": 17000, "period": "monthly",
        "item_type": None, "years": None}])
    assert r.status_code == 422, r.text
    # 同じ初期項目の種別が複数ある状態は拒否する
    item = {"kind": "pension_premium", "name": "年金保険料",
            "amount_yen": 17000, "period": "monthly",
            "item_type": None, "years": None}
    r = _create(client, category=TAX, items=[item, dict(item)])
    assert r.status_code == 422, r.text
    # 初期項目の単位は固定（円／月を円／年に変えて保存できない）
    r = _create(client, category=TAX,
                items=[{**item, "period": "annual"}])
    assert r.status_code == 422, r.text
    # 住居費・個別費用以外にタイプ・年数は付けられない
    r = _create(client, items=[{
        **_living_items()[0], "item_type": "periodic", "years": 1}])
    assert r.status_code == 422, r.text


def test_overwrite_replaces_only_saved_state(client):
    created = _create(client).json()
    r = client.put(f"/api/v1/saved-expense-states/{created['id']}",
                   json={"items": _living_items(45000)})
    assert r.status_code == 200, r.text
    assert r.json()["subtotal_annual_yen"] == 540000
    assert r.json()["name"] == "節約"
    view = client.get("/api/v1/expense-items").json()
    assert view["total_annual_yen"] == 0
    # 未完成行での上書きは拒否し、保存済みは変わらない
    r = client.put(f"/api/v1/saved-expense-states/{created['id']}",
                   json={"items": [{**_living_items()[0],
                                     "amount_yen": None}]})
    assert r.status_code == 422, r.text
    got = client.get(f"/api/v1/saved-expense-states/{created['id']}")
    assert got.json()["subtotal_annual_yen"] == 540000


def test_delete_saved_state(client):
    created = _create(client).json()
    other = _create(client, category=TAX, items=[]).json()
    r = client.delete(f"/api/v1/saved-expense-states/{created['id']}")
    assert r.status_code == 204, r.text
    r = client.get(f"/api/v1/saved-expense-states/{created['id']}")
    assert r.status_code == 404, r.text
    # 別分類の同名は残る
    assert client.get(
        f"/api/v1/saved-expense-states/{other['id']}"
    ).status_code == 200
    # 同じ名前で保存し直せる
    assert _create(client).status_code == 201


def test_missing_saved_state_is_404(client):
    for method, url, payload in [
            ("get", "/api/v1/saved-expense-states/999999", None),
            ("put", "/api/v1/saved-expense-states/999999",
             {"items": []}),
            ("delete", "/api/v1/saved-expense-states/999999", None)]:
        r = getattr(client, method)(url, json=payload) \
            if payload is not None else getattr(client, method)(url)
        assert r.status_code == 404, (method, r.text)


def test_expenses_page_has_save_bar_per_category(client):
    _create(client)
    _create(client, category=HOUSING, name="賃貸",
            items=_housing_items())
    r = client.get("/expenses")
    assert r.status_code == 200, r.text
    html = r.text
    for label in ("生活費", "住居費・個別費用", "税・社会保険"):
        assert f"保存した{label}" in html
        assert f"現在の{label}" in html
    assert html.count("名前をつけて保存") >= 3
    assert html.count("上書き保存") >= 3
    assert "節約" in html
    assert "賃貸" in html
    # 合計カードの表記は現行のまま
    assert '<div class="k">費用合計</div>' in html
    assert "1年目の生活費、住居費・個別費用、税・社会保険の合計です。" \
        in html
    assert "一度だけ、初年度以外の費用は含みません。" in html


def test_category_fragment_switches_display(client):
    created = _create(client).json()
    r = client.get("/expenses/category", params={
        "category": LIVING, "saved_state_id": created["id"]})
    assert r.status_code == 200, r.text
    assert "食費" in r.text
    assert "720,000円" in r.text
    r = client.get("/expenses/category", params={"category": LIVING})
    assert r.status_code == 200, r.text
    assert "食費" not in r.text
    # 別分類の保存済みはその分類の表示には使えない
    r = client.get("/expenses/category", params={
        "category": TAX, "saved_state_id": created["id"]})
    assert r.status_code == 404, r.text
    r = client.get("/expenses/category", params={
        "category": LIVING, "saved_state_id": 999999})
    assert r.status_code == 404, r.text
    r = client.get("/expenses/category", params={"category": "bogus"})
    assert r.status_code == 404, r.text
    r = client.get("/api/v1/saved-expense-states",
                   params={"category": "bogus"})
    assert r.status_code == 422, r.text


def test_incomplete_row_background_color():
    css = (Path(__file__).resolve().parent.parent
           / "web/app/static/app.css").read_text(encoding="utf-8")
    assert "tr.incomplete td" in css
    assert "#fbd9dc" in css
