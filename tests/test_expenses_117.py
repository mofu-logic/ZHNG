"""Issue #117: 「費用」画面（/expenses）の税・社会保険部分の仕様テスト。

仕様は Issue #117 のコメント（2026-12-17 決定）が正。要点:
- メニューは購入候補の下の区切り線の下、「資産」の下に「費用」。
- 分類ごとの枠（資産画面の属性ごとの節の型）で、今回は
  税・社会保険の枠だけ。将来の生活費枠と並ぶ前提の構造。
- 初期項目：年金保険料（円／月）、付加年金（円／月）、
  健康保険（円／年）、住民税（円／年）、所得税（円／年）。
  年金保険料の区分は持たず金額だけ。初期項目は初回だけ用意し、
  削除しても再表示しない。
- 最後の項目の次の行に＋を置いて項目追加。追加項目は
  年額・月額を選べる。項目名は編集可、項目は削除可。
- 即時保存（保存ボタンなし、トースト表示）。「即時保存です」の
  説明文は置かない。
- 合計は年額換算（月額は12倍）で表示する。
"""

import pytest


def _view(client):
    r = client.get("/api/v1/expense-items")
    assert r.status_code == 200, r.text
    return r.json()


def _items(client, category="tax_social_insurance"):
    for cat in _view(client)["categories"]:
        if cat["key"] == category:
            return cat["items"]
    raise AssertionError(f"category {category} not found")


def _by_name(client, name):
    for item in _items(client):
        if item["name"] == name:
            return item
    raise AssertionError(f"{name} not found")


def _put(client, item, **overrides):
    payload = {
        "name": item["name"],
        "amount_yen": item["amount_yen"],
        "period": item["period"],
    }
    payload.update(overrides)
    return client.put(f"/api/v1/expense-items/{item['id']}", json=payload)


def test_defaults_are_seeded_once(client):
    view = _view(client)
    assert [c["label"] for c in view["categories"]] == [
        "生活費", "住居費・個別費用", "税・社会保険"]
    items = _items(client)
    assert [(i["name"], i["period"]) for i in items] == [
        ("年金保険料", "monthly"),
        ("付加年金", "monthly"),
        ("健康保険", "annual"),
        ("住民税", "annual"),
        ("所得税", "annual"),
    ]
    assert all(i["amount_yen"] == 0 for i in items)
    assert view["total_annual_yen"] == 0
    # 2回目でも増えない
    assert len(_items(client)) == 5


def test_deleted_defaults_do_not_come_back(client):
    for name in ("付加年金", "所得税"):
        item = _by_name(client, name)
        r = client.delete(f"/api/v1/expense-items/{item['id']}")
        assert r.status_code == 204, r.text
    for _ in range(2):  # 再表示しても削除済みは復活しない
        assert [i["name"] for i in _items(client)] == [
            "年金保険料", "健康保険", "住民税"]


def test_total_is_annualized(client):
    pension = _by_name(client, "年金保険料")
    assert _put(client, pension, amount_yen=10_000).status_code == 200
    health = _by_name(client, "健康保険")
    assert _put(client, health, amount_yen=300_000).status_code == 200
    view = _view(client)
    # 月額は12倍して年額換算する
    assert view["total_annual_yen"] == 10_000 * 12 + 300_000
    cat = [c for c in view["categories"]
           if c["key"] == "tax_social_insurance"][0]
    assert cat["subtotal_annual_yen"] == view["total_annual_yen"]
    pension = _by_name(client, "年金保険料")
    assert pension["annual_amount_yen"] == 120_000


def test_create_custom_item_and_choose_period(client):
    r = client.post("/api/v1/expense-items",
                    json={"category": "tax_social_insurance"})
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["category"] == "tax_social_insurance"
    # 追加項目は最後に並び、年額・月額を選べる
    assert _items(client)[-1]["id"] == item["id"]
    r = _put(client, item, name="  介護保険  ", amount_yen=5_000,
             period="monthly")
    assert r.status_code == 200, r.text
    saved = _by_name(client, "介護保険")
    assert saved["period"] == "monthly"
    assert saved["annual_amount_yen"] == 60_000
    r = _put(client, saved, period="annual")
    assert r.status_code == 200, r.text
    assert _by_name(client, "介護保険")["annual_amount_yen"] == 5_000
    # 追加項目も削除できる
    r = client.delete(f"/api/v1/expense-items/{item['id']}")
    assert r.status_code == 204, r.text
    assert item["id"] not in [i["id"] for i in _items(client)]


def test_default_item_period_is_fixed(client):
    # 初期項目の単位（円／月・円／年）は仕様で決まっているため
    # 変更できない。理由と対処が分かるエラーで拒否する。
    pension = _by_name(client, "年金保険料")
    r = _put(client, pension, period="annual")
    assert r.status_code == 422, r.text
    assert "年金保険料" in r.json()["detail"]
    assert _by_name(client, "年金保険料")["period"] == "monthly"


def test_validation(client):
    assert client.post(
        "/api/v1/expense-items", json={"category": "other"}
    ).status_code == 422
    pension = _by_name(client, "年金保険料")
    assert _put(client, pension, name="   ").status_code == 422
    assert _put(client, pension, name="あ" * 101).status_code == 422
    assert _put(client, pension, amount_yen=-1).status_code == 422
    assert _put(client, pension, period="weekly").status_code == 422


def test_missing_item_is_404(client):
    _view(client)
    r = client.put("/api/v1/expense-items/999999", json={
        "name": "x", "amount_yen": 0, "period": "annual"})
    assert r.status_code == 404
    assert "費用項目" in r.json()["detail"]
    r = client.delete("/api/v1/expense-items/999999")
    assert r.status_code == 404


def test_expenses_page(client):
    pension = _by_name(client, "年金保険料")
    _put(client, pension, amount_yen=10_000)
    health = _by_name(client, "健康保険")
    _put(client, health, amount_yen=300_000)
    r = client.post("/api/v1/expense-items",
                    json={"category": "tax_social_insurance"})
    assert r.status_code == 201, r.text

    r = client.get("/expenses")
    assert r.status_code == 200
    html = r.text
    for label in ("費用", "税・社会保険", "年金保険料", "付加年金",
                  "健康保険", "住民税", "所得税"):
        assert label in html
    # 合計は年額換算で表示する
    assert "420,000" in html
    assert "年額換算" in html
    # 単位が項目ごとに分かる
    assert 'aria-label="年金保険料の金額（円／月）"' in html
    assert 'aria-label="健康保険の金額（円／年）"' in html
    # 追加（＋）ボタンは対象を明示する
    assert "税・社会保険の項目を追加する" in html
    # 追加項目は年額・月額を選べる（選択欄がある）
    assert 'aria-label="新しい項目の単位"' in html
    # 全項目に削除ボタンがある
    assert 'aria-label="年金保険料を削除する"' in html
    assert 'aria-label="新しい項目を削除する"' in html
    # 保存ボタンは置かない（即時保存）。説明文も置かない
    assert "費用を保存" not in html
    assert "即時保存" not in html
    assert "即時に保存" not in html


def test_sidebar_has_expenses_below_assets(client):
    html = client.get("/expenses").text
    candidates = html.index('href="/stocks/holdings"')
    divider = html.index("side-divider")
    assets = html.index('href="/assets"')
    expenses = html.index('href="/expenses"')
    settings = html.index('href="/settings"')
    assert candidates < divider < assets < expenses < settings
    assert ">費用と税金<" in html


def test_concurrent_delete_second_raises_not_found():
    # 同じ項目を同時に削除すると、後続はSELECT後に先行削除で
    # 消えてDELETEが0件になる。500ではなく404に対応する
    # ExpenseItemNotFound になること（資産項目と同じ形）。
    from app.core.expenses import ExpenseItemNotFound, delete_item

    row = {
        "id": 1, "category": "tax_social_insurance", "kind": "custom",
        "name": "新しい項目", "amount_yen": 0, "period": "annual",
    }

    class _Cursor:
        def __init__(self, result):
            self._result = result

        def fetchone(self):
            return self._result

    class _Conn:
        def execute(self, sql, params=None):
            if sql.startswith("SELECT"):
                return _Cursor(row)
            return _Cursor(None)  # 先行削除で既に消えている

        def commit(self):
            pass

    with pytest.raises(ExpenseItemNotFound):
        delete_item(_Conn(), row["id"])
