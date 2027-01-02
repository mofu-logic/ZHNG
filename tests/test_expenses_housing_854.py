"""Issue #854: 費用画面「住居費・個別費用」の仕様テスト。

モックの表の形式と確認点への回答で確定した仕様:
- 生活費と税・社会保険の間に置く。固定項目なし、追加・削除可。
- 固定列は項目名・タイプ、内容はタイプごとに文章形。タイプは
  定期的／期間限定／将来開始／一度だけの順。
- 費用合計に1年目の小計を含める。平均は使わない。
  定期的は1年に一度だけ小計に乗り、間隔2年以上・将来開始
  （2年目以降）・一度だけは開始時の年額「―」で含めない。
  一度だけは表の下に別合計を出す。
- 追加直後は項目名・タイプ・内容とも空。入力途中の行は
  再読み込み後も残し、必須がそろうまで合計に含めない。
  タイプ切替で入力値は残す。
"""
import psycopg
import pytest

from conftest import run_alembic, scratch_db_url

HOUSING = "housing_individual"


def _view(client):
    r = client.get("/api/v1/expense-items")
    assert r.status_code == 200, r.text
    return r.json()


def _cat(client, key):
    for cat in _view(client)["categories"]:
        if cat["key"] == key:
            return cat
    raise AssertionError(f"category {key} not found")


def _create(client, category=HOUSING):
    r = client.post("/api/v1/expense-items", json={"category": category})
    assert r.status_code == 201, r.text
    return r.json()


def _put(client, item, **overrides):
    payload = {
        "name": item["name"],
        "amount_yen": item["amount_yen"],
        "period": item["period"],
        "item_type": item["item_type"],
        "years": item["years"],
    }
    payload.update(overrides)
    return client.put(f"/api/v1/expense-items/{item['id']}", json=payload)


def _housing_item(client, item_id):
    for item in _cat(client, HOUSING)["items"]:
        if item["id"] == item_id:
            return item
    raise AssertionError(f"item {item_id} not found")


def test_category_order_and_empty_start(client):
    view = _view(client)
    assert [(c["key"], c["label"], c["description"])
            for c in view["categories"]] == [
        ("living_expenses", "生活費", "日常生活にかかる費用の基礎値"),
        (HOUSING, "住居費・個別費用",
         "住居費と、時期によってかかり方が変わる個別費用の基礎値"),
        ("tax_social_insurance", "税・社会保険",
         "税金と社会保険料の基礎値"),
    ]
    housing = view["categories"][1]
    assert housing["items"] == []
    assert housing["subtotal_annual_yen"] == 0
    assert housing["once_total_yen"] == 0
    assert view["total_annual_yen"] == 0


def test_create_is_empty_row(client):
    item = _create(client)
    assert item["category"] == HOUSING
    assert item["name"] == ""
    assert item["item_type"] is None
    assert item["amount_yen"] is None
    assert item["period"] is None
    assert item["years"] is None
    assert item["first_year_amount_yen"] is None
    assert item["is_complete"] is False
    # 再読み込み（再取得）後も空の行が残る
    assert _housing_item(client, item["id"])["name"] == ""
    assert _cat(client, HOUSING)["subtotal_annual_yen"] == 0
    assert _view(client)["total_annual_yen"] == 0


@pytest.mark.parametrize("item_type,years,amount,period,first_year", [
    # 期間限定：1年目にかかる（毎月は12倍、毎年はそのまま）
    ("until", 5, 80_000, "monthly", 960_000),
    ("until", 1, 120_000, "annual", 120_000),
    # 将来開始：1年目以降は含め、2年目以降は含めない
    ("from", 1, 15_000, "monthly", 180_000),
    ("from", 6, 15_000, "monthly", None),
    ("from", 6, 180_000, "annual", None),
    # 定期的：1年に一度は含め、間隔2年以上は含めない（平均しない）
    ("periodic", 1, 300_000, None, 300_000),
    ("periodic", 10, 200_000, None, None),
    ("periodic", 2, 200_000, None, None),
    # 一度だけ：含めない
    ("once", 5, 30_000_000, None, None),
    ("once", 1, 30_000_000, None, None),
])
def test_first_year_amount_by_type(
        client, item_type, years, amount, period, first_year):
    item = _create(client)
    r = _put(client, item, name="項目A", item_type=item_type,
             years=years, amount_yen=amount, period=period)
    assert r.status_code == 200, r.text
    saved = r.json()["item"]
    assert saved["is_complete"] is True
    assert saved["first_year_amount_yen"] == first_year
    housing = _cat(client, HOUSING)
    assert housing["subtotal_annual_yen"] == (first_year or 0)
    assert _view(client)["total_annual_yen"] == (first_year or 0)


def test_subtotal_total_and_once_total(client):
    # 生活費・税・社会保険と合算される
    living = _create(client, "living_expenses")
    r = client.put(f"/api/v1/expense-items/{living['id']}", json={
        "name": "項目L", "amount_yen": 10_000, "period": "monthly"})
    assert r.status_code == 200, r.text
    cases = [
        ("家賃", "until", 5, 80_000, "monthly"),        # 960,000
        ("旅行", "periodic", 1, 300_000, None),         # 300,000
        ("買い替え", "periodic", 10, 200_000, None),    # 含めない
        ("修繕積立", "from", 6, 15_000, "monthly"),     # 含めない
        ("購入", "once", 5, 30_000_000, None),          # 別合計
        ("購入2", "once", 3, 1_000_000, None),          # 別合計
    ]
    for name, item_type, years, amount, period in cases:
        item = _create(client)
        r = _put(client, item, name=name, item_type=item_type,
                 years=years, amount_yen=amount, period=period)
        assert r.status_code == 200, r.text
    housing = _cat(client, HOUSING)
    assert housing["subtotal_annual_yen"] == 960_000 + 300_000
    assert housing["once_total_yen"] == 31_000_000
    assert _view(client)["total_annual_yen"] == 120_000 + 1_260_000


@pytest.mark.parametrize("overrides", [
    # タイプだけ選んだ状態
    {"item_type": "until"},
    # 年数だけ／金額だけ／毎月・毎年だけ
    {"item_type": "until", "years": 5},
    {"item_type": "until", "amount_yen": 80_000, "period": "monthly"},
    {"item_type": "until", "years": 5, "amount_yen": 80_000},
    {"item_type": "from", "years": 1, "amount_yen": 15_000},
    {"item_type": "periodic", "amount_yen": 200_000},
    {"item_type": "periodic", "years": 1},
    # 年数が空でも金額が入った一度だけは未完成で別合計から除外
    {"item_type": "once", "amount_yen": 30_000_000},
    {"item_type": "once", "years": 5},
    # 名前だけ
    {"name": "項目A"},
])
def test_incomplete_rows_are_kept_and_excluded(client, overrides):
    item = _create(client)
    r = _put(client, item, **overrides)
    assert r.status_code == 200, r.text
    saved = _housing_item(client, item["id"])
    assert saved["is_complete"] is False
    assert saved["first_year_amount_yen"] is None
    for key, value in overrides.items():
        assert saved[key] == value
    housing = _cat(client, HOUSING)
    assert housing["subtotal_annual_yen"] == 0
    assert housing["once_total_yen"] == 0
    assert _view(client)["total_annual_yen"] == 0


def test_type_switch_keeps_values(client):
    item = _create(client)
    r = _put(client, item, name="項目A", item_type="until", years=5,
             amount_yen=80_000, period="monthly")
    assert r.status_code == 200, r.text
    # 毎月／毎年を出さないタイプへ切り替えても値は残る
    r = _put(client, r.json()["item"], item_type="periodic")
    assert r.status_code == 200, r.text
    saved = r.json()["item"]
    assert (saved["years"], saved["amount_yen"], saved["period"]) == (
        5, 80_000, "monthly")
    # 戻すと元の入力のまま計算される
    r = _put(client, saved, item_type="until")
    assert r.json()["item"]["first_year_amount_yen"] == 960_000
    # タイプを空に戻しても値は残り、合計からは外れる
    r = _put(client, r.json()["item"], item_type=None)
    saved = r.json()["item"]
    assert saved["amount_yen"] == 80_000
    assert saved["first_year_amount_yen"] is None
    assert _cat(client, HOUSING)["subtotal_annual_yen"] == 0


def test_validation(client):
    item = _create(client)
    assert _put(client, item, years=0).status_code == 422
    assert _put(client, item, years=-1).status_code == 422
    assert _put(client, item, amount_yen=-1).status_code == 422
    assert _put(client, item, item_type="weekly").status_code == 422
    assert _put(client, item, period="weekly").status_code == 422
    assert _put(client, item, name="あ" * 101).status_code == 422
    # 既存分類は空欄を受け付けない（現行の必須を弱めない）
    living = _create(client, "living_expenses")
    r = client.put(f"/api/v1/expense-items/{living['id']}", json={
        "name": "", "amount_yen": None, "period": None})
    assert r.status_code == 422
    # 既存分類にタイプ・年数は持たせない
    r = client.put(f"/api/v1/expense-items/{living['id']}", json={
        "name": "項目L", "amount_yen": 0, "period": "monthly",
        "item_type": "once", "years": 5})
    assert r.status_code == 422


def test_delete_housing_item(client):
    item = _create(client)
    _put(client, item, name="項目A", item_type="until", years=5,
         amount_yen=80_000, period="monthly")
    r = client.delete(f"/api/v1/expense-items/{item['id']}")
    assert r.status_code == 204, r.text
    assert _cat(client, HOUSING)["items"] == []
    assert _view(client)["total_annual_yen"] == 0


def test_page_form_and_labels(client):
    cases = [
        ("家賃", "until", 5, 80_000, "monthly"),
        ("旅行", "periodic", 1, 300_000, None),
        ("買い替え", "periodic", 10, 200_000, None),
        ("購入", "once", 5, 30_000_000, None),
    ]
    for name, item_type, years, amount, period in cases:
        item = _create(client)
        _put(client, item, name=name, item_type=item_type, years=years,
             amount_yen=amount, period=period)
    _create(client)  # 入力途中の空の行
    html = client.get("/expenses").text
    # 並びは生活費→住居費・個別費用→税・社会保険
    assert html.index("<h2>生活費</h2>") < html.index(
        "<h2>住居費・個別費用</h2>") < html.index("<h2>税・社会保険</h2>")
    assert "住居費と、時期によってかかり方が変わる個別費用の基礎値" in html
    # 合計カードの見出しは「費用合計」、説明は正確に2行
    assert '<div class="k">費用合計</div>' in html
    assert "1年目の生活費、住居費・個別費用、税・社会保険の合計です。" in html
    assert "一度だけ、初年度以外の費用は含みません。" in html
    assert "費用合計（年額換算）" not in html
    # 列名と文形
    for text in ("開始時の年額", "年目まで", "年に一度", "年目に",
                 "選択してください", "定期的", "期間限定", "将来開始",
                 "一度だけ", "毎月", "毎年"):
        assert text in html
    # タイプの並び順
    housing = html[html.index("<h2>住居費・個別費用</h2>"):
                   html.index("<h2>税・社会保険</h2>")]
    assert housing.index("定期的") < housing.index("期間限定") < \
        housing.index("将来開始") < housing.index("一度だけ")
    # 小計と一度だけの別合計、初年度にかからない行は「―」
    assert "小計（開始時の年額・費用合計に含めます）" in housing
    assert "1,260,000円" in housing
    assert "一度だけの費用 合計 30,000,000円（小計に含めません）" in housing
    assert "―" in housing
    assert "住居費・個別費用の項目を追加する" in housing
    # 置かない説明文
    assert "タイプを選ぶと" not in html


def test_page_empty_housing(client):
    html = client.get("/expenses").text
    housing = html[html.index("<h2>住居費・個別費用</h2>"):
                   html.index("<h2>税・社会保険</h2>")]
    assert "項目はまだありません。" in housing
    assert "小計（開始時の年額・費用合計に含めます）" in housing
    assert "0円" in housing
    assert "一度だけの費用" not in housing


def test_migration_housing_category(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", "0060_saved_asset_states")
    scratch_db.execute(
        "INSERT INTO expense_items(category, kind, name, amount_yen,"
        " period) VALUES ('living_expenses', 'custom', '項目L', 1000,"
        " 'monthly')")
    scratch_db.commit()
    with pytest.raises(psycopg.errors.CheckViolation):
        scratch_db.execute(
            "INSERT INTO expense_items(category, kind, name)"
            " VALUES ('housing_individual', 'custom', '')")
    scratch_db.rollback()

    run_alembic(url, "upgrade", "head")
    # 入力途中の行（全て未設定）を入れられ、既存行は残る
    scratch_db.execute(
        "INSERT INTO expense_items(category, kind, name)"
        " VALUES ('housing_individual', 'custom', '')")
    scratch_db.commit()
    rows = scratch_db.execute(
        "SELECT category, name, amount_yen, period, item_type, years"
        " FROM expense_items ORDER BY id").fetchall()
    assert rows == [
        ("living_expenses", "項目L", 1000, "monthly", None, None),
        (HOUSING, "", None, None, None, None),
    ]
    # 年数は1以上、タイプは許可リスト
    with pytest.raises(psycopg.errors.CheckViolation):
        scratch_db.execute(
            "INSERT INTO expense_items(category, kind, name, years)"
            " VALUES ('housing_individual', 'custom', 'x', 0)")
    scratch_db.rollback()
    scratch_db.commit()

    # downgrade は住居費・個別費用の行を落として制約を戻す
    run_alembic(url, "downgrade", "0060_saved_asset_states")
    rows = scratch_db.execute(
        "SELECT category, name FROM expense_items ORDER BY id").fetchall()
    assert rows == [("living_expenses", "項目L")]
    with pytest.raises(psycopg.errors.CheckViolation):
        scratch_db.execute(
            "INSERT INTO expense_items(category, kind, name)"
            " VALUES ('housing_individual', 'custom', '')")
    scratch_db.rollback()
