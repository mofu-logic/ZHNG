"""Issue #822: 費用画面に分類「生活費」を追加する仕様テスト。

合意（2026-12-29、モックの確認点8件）:
- 分類の並びは生活費を税・社会保険の上。説明文は
  「日常生活にかかる費用の基礎値」。
- 固定項目なし・初期項目なし（空から足す）。全行削除可、
  全行で単位（円／月・円／年）選択可。追加直後は
  「新しい項目」・0円・円／月。
- 空の状態は現行の空分類の形（「項目はまだありません。」＋
  見出し行と「＋」だけの表、小計0円）。
- 生活費小計は年額換算で、費用合計（年額換算）に含める。
  合計カード補足に分類別内訳は足さない。
- 税・社会保険は現行のまま（初期項目の単位固定、追加項目の
  追加直後の単位は円／年）。
- 住居費は生活費に含めず別分類を後で足す（この画面では
  賃貸／戸建ての区別を持たない）。
"""
import psycopg
import pytest

from conftest import run_alembic, scratch_db_url


def _view(client):
    r = client.get("/api/v1/expense-items")
    assert r.status_code == 200, r.text
    return r.json()


def _cat(client, key):
    for cat in _view(client)["categories"]:
        if cat["key"] == key:
            return cat
    raise AssertionError(f"category {key} not found")


def _create(client, category):
    r = client.post("/api/v1/expense-items", json={"category": category})
    assert r.status_code == 201, r.text
    return r.json()


def _put(client, item, **overrides):
    payload = {
        "name": item["name"],
        "amount_yen": item["amount_yen"],
        "period": item["period"],
    }
    payload.update(overrides)
    return client.put(f"/api/v1/expense-items/{item['id']}", json=payload)


def test_living_expenses_category_is_first_and_empty(client):
    view = _view(client)
    assert [(c["key"], c["label"], c["description"])
            for c in view["categories"]] == [
        ("living_expenses", "生活費", "日常生活にかかる費用の基礎値"),
        ("housing_individual", "住居費・個別費用",
         "住居費と、時期によってかかり方が変わる個別費用の基礎値"),
        ("tax_social_insurance", "税・社会保険", "税金と社会保険料の基礎値"),
    ]
    living = view["categories"][0]
    # 初期項目は用意しない（空から足す）
    assert living["items"] == []
    assert living["subtotal_annual_yen"] == 0
    # 税・社会保険の初期項目は現行のまま
    assert [i["name"] for i in view["categories"][2]["items"]] == [
        "年金保険料", "付加年金", "健康保険", "住民税", "所得税"]
    assert view["total_annual_yen"] == 0


def test_create_living_item_defaults_to_monthly(client):
    item = _create(client, "living_expenses")
    assert item["category"] == "living_expenses"
    assert item["name"] == "新しい項目"
    assert item["amount_yen"] == 0
    assert item["period"] == "monthly"
    assert item["period_label"] == "円／月"
    assert item["period_editable"] is True
    # 税・社会保険の追加項目は現行どおり円／年
    tax_item = _create(client, "tax_social_insurance")
    assert tax_item["period"] == "annual"


def test_living_subtotal_and_total_are_annualized(client):
    item = _create(client, "living_expenses")
    r = _put(client, item, name="項目A", amount_yen=10_000)
    assert r.status_code == 200, r.text
    view = r.json()
    living = view["categories"][0]
    assert living["items"][0]["annual_amount_yen"] == 120_000
    assert living["subtotal_annual_yen"] == 120_000
    assert view["total_annual_yen"] == 120_000

    # 税・社会保険と合算される
    pension = _cat(client, "tax_social_insurance")["items"][0]
    r = _put(client, pension, amount_yen=5_000)
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["categories"][2]["subtotal_annual_yen"] == 60_000
    assert view["total_annual_yen"] == 180_000


def test_every_living_item_period_is_editable(client):
    first = _create(client, "living_expenses")
    second = _create(client, "living_expenses")
    for item in (first, second):
        r = _put(client, item, amount_yen=12_000, period="annual")
        assert r.status_code == 200, r.text
        assert r.json()["item"]["annual_amount_yen"] == 12_000
        r = _put(client, r.json()["item"], period="monthly")
        assert r.status_code == 200, r.text
        assert r.json()["item"]["annual_amount_yen"] == 144_000
    assert all(i["period_editable"]
               for i in _cat(client, "living_expenses")["items"])


def test_delete_all_living_items_returns_to_empty(client):
    ids = [_create(client, "living_expenses")["id"] for _ in range(2)]
    for item_id in ids:
        r = client.delete(f"/api/v1/expense-items/{item_id}")
        assert r.status_code == 204, r.text
    for _ in range(2):  # 再表示しても初期項目は生えない
        living = _cat(client, "living_expenses")
        assert living["items"] == []
        assert living["subtotal_annual_yen"] == 0
    # 税・社会保険には影響しない
    assert len(_cat(client, "tax_social_insurance")["items"]) == 5


def test_living_expenses_page(client):
    item = _create(client, "living_expenses")
    _put(client, item, name="項目A", amount_yen=10_000)
    html = client.get("/expenses").text
    # 生活費が税・社会保険の上に出る
    assert html.index("<h2>生活費</h2>") < html.index("<h2>税・社会保険</h2>")
    assert "日常生活にかかる費用の基礎値" in html
    assert "生活費の項目を追加する" in html
    assert "税・社会保険の項目を追加する" in html
    # 全行で単位を選べる（選択欄がある）
    assert 'aria-label="項目Aの単位"' in html
    assert 'aria-label="項目Aの金額（円／月）"' in html
    assert 'aria-label="項目Aを削除する"' in html
    # 小計は年額換算。合計カードは1年目の合計（Issue #854、見出しは #1034）
    assert "120,000円" in html
    assert '<div class="k">費用合計</div>' in html
    assert "1年目の生活費、住居費・個別費用、税・社会保険の合計です。" in html


def test_living_expenses_empty_page(client):
    html = client.get("/expenses").text
    living = html[html.index("<h2>生活費</h2>"):html.index("<h2>税・社会保険</h2>")]
    assert "項目はまだありません。" in living
    assert "小計（年額換算）" in living
    assert "0円" in living
    # 見出し行と「＋」だけの表
    assert "<th scope=\"col\">項目名</th>" in living
    assert "生活費の項目を追加する" in living


def test_unknown_category_is_still_rejected(client):
    assert client.post(
        "/api/v1/expense-items", json={"category": "housing"}
    ).status_code == 422


def test_migration_allows_living_expenses(scratch_db):
    # 0058 時点では生活費分類を入れられない（CHECK 制約）
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", "0058_ir_dividend_periods")
    scratch_db.execute(
        "INSERT INTO expense_items(category, kind, name, amount_yen, period)"
        " VALUES ('tax_social_insurance', 'custom', '項目T', 0, 'annual')")
    scratch_db.commit()
    with pytest.raises(psycopg.errors.CheckViolation):
        scratch_db.execute(
            "INSERT INTO expense_items(category, kind, name, amount_yen, period)"
            " VALUES ('living_expenses', 'custom', '項目A', 0, 'monthly')")
    scratch_db.rollback()

    # head へ上げると生活費を入れられ、既存行は残る
    run_alembic(url, "upgrade", "head")
    scratch_db.execute(
        "INSERT INTO expense_items(category, kind, name, amount_yen, period)"
        " VALUES ('living_expenses', 'custom', '項目A', 0, 'monthly')")
    scratch_db.commit()
    rows = scratch_db.execute(
        "SELECT category, name FROM expense_items ORDER BY id").fetchall()
    assert rows == [("tax_social_insurance", "項目T"),
                    ("living_expenses", "項目A")]
    scratch_db.commit()  # ロックを手放してから alembic を実行する

    # downgrade は生活費の行を落として制約を戻す（税・社会保険は残る）
    run_alembic(url, "downgrade", "0058_ir_dividend_periods")
    rows = scratch_db.execute(
        "SELECT category, name FROM expense_items ORDER BY id").fetchall()
    assert rows == [("tax_social_insurance", "項目T")]
    with pytest.raises(psycopg.errors.CheckViolation):
        scratch_db.execute(
            "INSERT INTO expense_items(category, kind, name, amount_yen, period)"
            " VALUES ('living_expenses', 'custom', '項目A', 0, 'monthly')")
    scratch_db.rollback()
