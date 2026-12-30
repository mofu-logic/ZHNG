"""Issue #846: 資産画面の名前付き保存の仕様テスト。

仕様は Issue #846（モック合意）が正。要点:
- 保存済み状態は名前・保存日時と項目一覧（分類・種別・項目名・
  金額・掛け金・並び順）を丸ごと複製して持つ。対象日は持たない。
  取り込み時点は持ち込まない。合計・小計は項目から導出する。
- 同じ名前（「現在の資産」を含む）では保存できず理由を示す。
- 上書き保存は保存済み状態だけを置き換え、現在の資産は変えない。
- 公的年金（受給見込額）は保存済み状態でも小計・合計に含めない。
- 削除不可の種別を欠く状態でも保存できる（Issue #850。必須項目の
  縛りは入れない）。掛け金を付けられない項目への掛け金や、同じ
  削除不可の種別が複数ある状態は、APIでも理由を示して拒否する。
"""


def _current_items(client):
    r = client.get("/api/v1/asset-items")
    assert r.status_code == 200, r.text
    items = []
    for cat in r.json()["categories"]:
        for item in cat["items"]:
            items.append({
                "category": cat["key"],
                "kind": item["kind"],
                "name": item["name"],
                "amount_yen": item["amount_yen"],
                "monthly_contribution_yen":
                    item["monthly_contribution_yen"],
            })
    return items


def _set_amount(items, name, amount):
    for item in items:
        if item["name"] == name:
            item["amount_yen"] = amount
    return items


def _create(client, name="2026年末の想定", items=None):
    if items is None:
        items = _current_items(client)
    return client.post("/api/v1/saved-asset-states",
                       json={"name": name, "items": items})


def test_create_list_and_get_saved_state(client):
    items = _set_amount(_current_items(client), "銀行預金", 2500000)
    items = _set_amount(items, "公的年金", 150000)
    r = _create(client, items=items)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["name"] == "2026年末の想定"
    assert created["saved_at"]
    # 公的年金の受給見込額（円／月）は合計に含めない
    assert created["total_yen"] == 2500000
    assert created["current_total_yen"] == 0
    pension = next(c for c in created["categories"]
                   if c["key"] == "pension")
    assert pension["subtotal_yen"] == 0
    # 取り込み時点は保存済み状態に持ち込まない
    for cat in created["categories"]:
        for item in cat["items"]:
            assert item["imported_at"] is None

    r = client.get("/api/v1/saved-asset-states")
    assert r.status_code == 200, r.text
    assert [s["name"] for s in r.json()] == ["2026年末の想定"]

    r = client.get(f"/api/v1/saved-asset-states/{created['id']}")
    assert r.status_code == 200, r.text
    assert r.json()["total_yen"] == 2500000
    # 現在の資産は変わっていない
    view = client.get("/api/v1/asset-items").json()
    assert view["total_yen"] == 0


def test_duplicate_and_reserved_names_are_rejected(client):
    assert _create(client).status_code == 201
    r = _create(client)
    assert r.status_code == 409, r.text
    assert "同じ名前では保存できません" in r.json()["detail"]
    r = _create(client, name="現在の資産")
    assert r.status_code == 409, r.text
    assert "同じ名前では保存できません" in r.json()["detail"]
    r = _create(client, name="  ")
    assert r.status_code == 422, r.text


def test_overwrite_replaces_only_saved_state(client):
    created = _create(client).json()
    items = _set_amount(_current_items(client), "銀行預金", 3000000)
    r = client.put(f"/api/v1/saved-asset-states/{created['id']}",
                   json={"items": items})
    assert r.status_code == 200, r.text
    assert r.json()["total_yen"] == 3000000
    assert r.json()["name"] == "2026年末の想定"
    view = client.get("/api/v1/asset-items").json()
    assert view["total_yen"] == 0


def test_delete_saved_state(client):
    created = _create(client).json()
    r = client.delete(f"/api/v1/saved-asset-states/{created['id']}")
    assert r.status_code == 204, r.text
    r = client.get(f"/api/v1/saved-asset-states/{created['id']}")
    assert r.status_code == 404, r.text
    assert client.get("/api/v1/saved-asset-states").json() == []
    # 同じ名前で保存し直せる
    assert _create(client).status_code == 201


def test_missing_saved_state_is_404(client):
    for method, url, payload in [
            ("get", "/api/v1/saved-asset-states/999999", None),
            ("put", "/api/v1/saved-asset-states/999999",
             {"items": _current_items(client)}),
            ("delete", "/api/v1/saved-asset-states/999999", None)]:
        r = getattr(client, method)(url, json=payload) \
            if payload is not None else getattr(client, method)(url)
        assert r.status_code == 404, (method, r.text)
        assert "再読み込み" in r.json()["detail"]


def test_saved_state_validation(client):
    # 同じ削除不可の種別が複数ある状態は整合性として拒否する
    items = _current_items(client)
    items.append(dict(next(i for i in items if i["kind"] == "stock")))
    r = _create(client, items=items)
    assert r.status_code == 422, r.text
    assert "株" in r.json()["detail"]

    items = _current_items(client)
    for item in items:
        if item["name"] == "銀行預金":
            item["monthly_contribution_yen"] = 1000
    r = _create(client, items=items)
    assert r.status_code == 422, r.text
    assert "掛け金" in r.json()["detail"]

    items = _current_items(client)
    for item in items:
        if item["kind"] == "stock":
            item["category"] = "cash"
    r = _create(client, items=items)
    assert r.status_code == 422, r.text


def test_missing_items_can_be_saved_and_resaved(client):
    # Issue #850: 現在の資産に無い項目（移行済みの確定拠出年金等）が
    # あっても、新規保存・読み込み後の編集と上書き保存・別名での
    # 再保存ができる。削除不可の種別をすべて欠く状態も同じ。
    items = [i for i in _current_items(client) if i["kind"] != "dc"]
    items = _set_amount(items, "銀行預金", 2500000)
    r = _create(client, items=items)
    assert r.status_code == 201, r.text
    created = r.json()
    kinds = [i["kind"] for c in created["categories"]
             for i in c["items"]]
    assert "dc" not in kinds
    assert created["total_yen"] == 2500000

    # 読み込み後の下書き編集→上書き保存
    loaded = client.get(
        f"/api/v1/saved-asset-states/{created['id']}").json()
    draft = [{"category": c["key"], "kind": i["kind"],
              "name": i["name"], "amount_yen": i["amount_yen"],
              "monthly_contribution_yen":
                  i["monthly_contribution_yen"]}
             for c in loaded["categories"] for i in c["items"]]
    draft = _set_amount(draft, "銀行預金", 3000000)
    r = client.put(f"/api/v1/saved-asset-states/{created['id']}",
                   json={"items": draft})
    assert r.status_code == 200, r.text
    assert r.json()["total_yen"] == 3000000

    # 読み込んだ内容を別名で再保存
    r = _create(client, name="別の想定", items=draft)
    assert r.status_code == 201, r.text

    # 削除不可の種別をすべて欠く状態、項目が1つも無い状態も保存できる
    protected = {"stock", "investment_trust", "public_pension",
                 "dc", "ideco"}
    items = [i for i in _current_items(client)
             if i["kind"] not in protected]
    r = _create(client, name="削除不可なし", items=items)
    assert r.status_code == 201, r.text
    r = _create(client, name="項目なし", items=[])
    assert r.status_code == 201, r.text
    assert r.json()["total_yen"] == 0
    r = client.put(f"/api/v1/saved-asset-states/{r.json()['id']}",
                   json={"items": []})
    assert r.status_code == 200, r.text


def test_renamed_and_deletable_removed_items_can_be_saved(client):
    # Issue #850 追加: 項目名は変更できるため、項目名で縛らない。
    # 対象の見極めは種別で行い、削除可能な項目（銀行預金等）を
    # 除いた状態や、改名した項目でも保存できる。
    items = [i for i in _current_items(client)
             if i["kind"] not in ("bank_deposit", "broker_cash", "dc")]
    for item in items:
        if item["kind"] == "stock":
            item["name"] = "改名した株"
        if item["kind"] == "public_pension":
            item["name"] = "改名した年金"
            item["amount_yen"] = 1800000
    # 同じ項目名の任意項目が複数あっても縛らない
    items.append({"category": "cash", "kind": "custom",
                  "name": "改名した株", "amount_yen": 1000,
                  "monthly_contribution_yen": None})
    r = _create(client, name="改名あり", items=items)
    assert r.status_code == 201, r.text
    names = [i["name"] for c in r.json()["categories"]
             for i in c["items"]]
    assert "改名した株" in names and "改名した年金" in names
    # 公的年金は改名しても小計・合計に含めない（種別で見極める）
    assert r.json()["total_yen"] == 1000
    # 種類（kind）は項目名から推測せず、保存時点の値をレコードに
    # 複製して持つ（グラフ描画で種類を使うため）。読み込み後も
    # 改名した項目の種類がそのまま残る。
    loaded = client.get(
        f"/api/v1/saved-asset-states/{r.json()['id']}").json()
    kind_by_name = {i["name"]: i["kind"]
                    for c in loaded["categories"] for i in c["items"]}
    assert kind_by_name["改名した年金"] == "public_pension"
    assert sorted(i["kind"] for c in loaded["categories"]
                  for i in c["items"] if i["name"] == "改名した株") == [
                      "custom", "stock"]


def test_stock_values_do_not_mutate_current(client):
    items = _current_items(client)
    stock = next(i for i in items if i["kind"] == "stock")
    view = client.get("/api/v1/asset-items").json()
    stock_id = next(
        i["id"] for c in view["categories"] for i in c["items"]
        if i["kind"] == "stock")
    r = client.put(f"/api/v1/asset-items/{stock_id}", json={
        "name": stock["name"], "amount_yen": 123000,
        "monthly_contribution_yen": None})
    assert r.status_code == 200, r.text
    r = client.get("/api/v1/asset-items/stock-values")
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"stock_value_yen",
                             "investment_trust_value_yen"}
    view = client.get("/api/v1/asset-items").json()
    amount = next(
        i["amount_yen"] for c in view["categories"] for i in c["items"]
        if i["kind"] == "stock")
    assert amount == 123000


def test_assets_page_has_save_bar(client):
    assert _create(client).status_code == 201
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    html = r.text
    assert "保存した資産" in html
    assert 'id="saved-asset-select"' in html
    assert "現在の資産" in html
    assert "2026年末の想定" in html
    assert "名前をつけて保存" in html
    assert "上書き保存" in html
    # 現在の資産表示中は上書き保存・削除が無効
    assert 'id="saved-asset-overwrite" disabled' in html
    assert 'id="saved-asset-delete" disabled' in html
    # 対象日の入力は持たない
    assert "対象日" not in html


def test_assets_categories_fragment(client):
    items = _set_amount(_current_items(client), "銀行預金", 2500000)
    created = _create(client, items=items).json()
    r = client.get("/assets/categories",
                   params={"saved_state_id": created["id"]})
    assert r.status_code == 200, r.text
    assert 'value="2500000"' in r.text
    r = client.get("/assets/categories")
    assert r.status_code == 200, r.text
    assert 'value="2500000"' not in r.text
    r = client.get("/assets/categories",
                   params={"saved_state_id": 999999})
    assert r.status_code == 404, r.text
