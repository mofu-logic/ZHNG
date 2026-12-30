"""Issue #117: 「資産」画面（/assets）と資産項目APIの仕様テスト。

仕様は Issue #117 のコメント（2026-12-17 決定）が正。要点:
- 属性は運用資産／現金資産／年金資産の3つで、初期項目が初回だけ
  用意される。削除できる初期項目は削除しても再表示しない。
- 項目は追加・名前編集・金額編集ができ、年金資産の項目は
  公的年金を除いて掛け金（円／月。iDeCoが月額のため、年金
  資産で追加した任意項目も含む）も持つ。公的年金だけは
  受給見込額の形で例外。
- 公的年金は国民の義務のため基礎値として必須で削除できない
  （無い場合は0円を入れる）。年金資産の先頭に表示する。
  既存DBでも先頭になるよう、実装側で並びの是正
  （マイグレーション等）が必要。
- 消すと復活できない種別（確定拠出年金・iDeCo・投資信託）と、
  保有評価額の取り込み先である株（Issue #532）も削除できない。
  削除不可の項目は画面に削除ボタンを出さず（deletable=false）、
  DELETE APIでも理由と対処が分かるエラー（409）で拒否する。
- 銀行預金・証券会社預入金・任意追加の項目は削除できる。
- 公的年金の受給見込額（円／月）は小計・合計に含めない。
  行は金額カラム内に収まる形で、年額換算を添える（Issue #865）。
- 「保有評価額から取り込む」は保有株の評価額合計（最新株価×株数、
  株価未取得は除く）を株へ取り込み、取り込み時点を記録する。
  手で金額を直すと取り込み時点は消える。
- サイドメニューは購入候補の下に区切り線、その下に「資産」。
"""

import pytest

from tests.conftest import seed_stock_holding

# 削除不可の初期項目（属性, 項目名）。公的年金は基礎値として必須、
# 株は保有評価額の取り込み先（#532）、他は消すと種別（掛け金欄・
# 将来の取り込み対象）を復活できない。
PROTECTED_DEFAULTS = [
    ("investing", "株"),
    ("investing", "投資信託"),
    ("pension", "確定拠出年金"),
    ("pension", "iDeCo"),
    ("pension", "公的年金"),
]
# 削除可の初期項目（属性, 項目名）。
DELETABLE_DEFAULTS = [
    ("cash", "銀行預金"),
    ("cash", "証券会社預入金"),
]


def _view(client):
    r = client.get("/api/v1/asset-items")
    assert r.status_code == 200, r.text
    return r.json()


def _items(client, category):
    for cat in _view(client)["categories"]:
        if cat["key"] == category:
            return cat["items"]
    raise AssertionError(f"category {category} not found")


def _by_name(client, category, name):
    for item in _items(client, category):
        if item["name"] == name:
            return item
    raise AssertionError(f"{name} not found in {category}")


def _put(client, item, **overrides):
    payload = {
        "name": item["name"],
        "amount_yen": item["amount_yen"],
        "monthly_contribution_yen": item["monthly_contribution_yen"],
    }
    payload.update(overrides)
    return client.put(f"/api/v1/asset-items/{item['id']}", json=payload)


def test_defaults_are_seeded_once(client):
    view = _view(client)
    assert [c["label"] for c in view["categories"]] == [
        "運用資産", "現金資産", "年金資産"]
    assert [i["name"] for i in _items(client, "investing")] == [
        "株", "投資信託"]
    assert [i["name"] for i in _items(client, "cash")] == [
        "銀行預金", "証券会社預入金"]
    # 公的年金は年金資産の先頭（既存DBでも是正される前提）
    assert [i["name"] for i in _items(client, "pension")] == [
        "公的年金", "確定拠出年金", "iDeCo"]
    assert view["total_yen"] == 0
    # 2回目でも増えない
    assert len(_items(client, "investing")) == 2


def test_deleted_defaults_do_not_come_back(client):
    # 削除可の初期項目だけ消え、削除不可の項目は残る
    for category, name in DELETABLE_DEFAULTS:
        item = _by_name(client, category, name)
        r = client.delete(f"/api/v1/asset-items/{item['id']}")
        assert r.status_code == 204, r.text
    expected = {
        "investing": ["株", "投資信託"],
        "cash": [],
        "pension": ["公的年金", "確定拠出年金", "iDeCo"],
    }
    for _ in range(2):  # 再表示しても削除済みは復活しない
        view = _view(client)
        names = {c["key"]: [i["name"] for i in c["items"]]
                 for c in view["categories"]}
        assert names == expected
        assert view["total_yen"] == 0


def test_stock_is_not_deletable_but_cash_defaults_are(client, db):
    # #532: 株は deletable=false（画面に削除ボタンを出さない根拠）。
    # deletable は画面用ビューの項目で、API応答には含まれない。
    # 銀行預金・証券会社預入金は削除可のまま。
    from app.core.assets import asset_view

    _view(client)  # 初期項目を用意する
    items = {item["name"]: item
             for cat in asset_view(db)["categories"]
             for item in cat["items"]}
    stock = items["株"]
    assert stock["kind"] == "stock"
    assert stock["deletable"] is False
    for _category, name in DELETABLE_DEFAULTS:
        assert items[name]["deletable"] is True


@pytest.mark.parametrize("category,name", PROTECTED_DEFAULTS)
def test_protected_items_cannot_be_deleted(client, category, name):
    item = _by_name(client, category, name)
    r = client.delete(f"/api/v1/asset-items/{item['id']}")
    assert r.status_code == 409, f"{name}: {r.status_code} {r.text}"
    detail = r.json()["detail"]
    # 理由（削除できないこと）と対処（0円を入れること）が分かる
    assert "削除できません" in detail
    assert "0円" in detail
    if name == "株":
        # #532: 理由は保有評価額の取り込み先であること、対処は
        # 保有が無い場合に0円にすること
        assert "保有評価額の取り込み先" in detail
        assert "保有が無い場合は0円" in detail
    if name == "公的年金":
        assert "無い場合は0円を入れてください" in detail
    if name in ("確定拠出年金", "iDeCo"):
        # 掛け金も0円にしないと対処として不完全
        assert "掛け金" in detail
    # 拒否されても項目は残る
    assert _by_name(client, category, name)["id"] == item["id"]


@pytest.mark.parametrize("category,name", DELETABLE_DEFAULTS)
def test_deletable_defaults_can_be_deleted(client, category, name):
    item = _by_name(client, category, name)
    r = client.delete(f"/api/v1/asset-items/{item['id']}")
    assert r.status_code == 204, r.text
    assert name not in [i["name"] for i in _items(client, category)]


def test_custom_item_can_be_deleted(client):
    r = client.post("/api/v1/asset-items", json={"category": "cash"})
    assert r.status_code == 201, r.text
    item = r.json()
    r = client.delete(f"/api/v1/asset-items/{item['id']}")
    assert r.status_code == 204, r.text
    assert item["id"] not in [i["id"] for i in _items(client, "cash")]


def test_assets_page_hides_delete_button_for_protected_items(client):
    r = client.post("/api/v1/asset-items", json={"category": "cash"})
    assert r.status_code == 201, r.text
    html = client.get("/assets").text
    for _category, name in PROTECTED_DEFAULTS:
        assert f'aria-label="{name}を削除する"' not in html
    for _category, name in DELETABLE_DEFAULTS:
        assert f'aria-label="{name}を削除する"' in html
    # 任意追加の項目（初期名）にも削除ボタンがある
    assert 'aria-label="新しい項目を削除する"' in html


def test_public_pension_is_first_in_pension_category(client):
    # APIの並び
    pension = _items(client, "pension")
    assert pension[0]["name"] == "公的年金"
    assert pension[0]["kind"] == "public_pension"
    # 画面の表示順（年金資産の中で公的年金が最初）
    html = client.get("/assets").text
    assert (html.index('value="公的年金"')
            < html.index('value="確定拠出年金"')
            < html.index('value="iDeCo"'))


def test_update_amounts_and_totals_exclude_public_pension(client):
    stock = _by_name(client, "investing", "株")
    r = _put(client, stock, amount_yen=1_000_000)
    assert r.status_code == 200, r.text
    bank = _by_name(client, "cash", "銀行預金")
    assert _put(client, bank, amount_yen=500_000).status_code == 200
    dc = _by_name(client, "pension", "確定拠出年金")
    r = _put(client, dc, amount_yen=300_000,
             monthly_contribution_yen=20_000)
    assert r.status_code == 200, r.text
    public = _by_name(client, "pension", "公的年金")
    assert _put(client, public, amount_yen=100_000).status_code == 200

    view = _view(client)
    subtotals = {c["key"]: c["subtotal_yen"] for c in view["categories"]}
    assert subtotals == {
        "investing": 1_000_000, "cash": 500_000, "pension": 300_000}
    # 公的年金の見込額 100,000円／月 は合計に入らない
    assert view["total_yen"] == 1_800_000
    dc = _by_name(client, "pension", "確定拠出年金")
    assert dc["monthly_contribution_yen"] == 20_000
    assert "annual_contribution_yen" not in dc


def test_create_and_rename_custom_item(client):
    r = client.post("/api/v1/asset-items", json={"category": "cash"})
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["category"] == "cash"
    r = _put(client, item, name="  外貨預金  ", amount_yen=10_000)
    assert r.status_code == 200, r.text
    renamed = _by_name(client, "cash", "外貨預金")
    assert renamed["amount_yen"] == 10_000
    # 追加項目は属性の最後に並ぶ
    assert _items(client, "cash")[-1]["name"] == "外貨預金"


def test_validation(client):
    assert client.post(
        "/api/v1/asset-items", json={"category": "other"}
    ).status_code == 422
    stock = _by_name(client, "investing", "株")
    assert _put(client, stock, name="   ").status_code == 422
    assert _put(client, stock, name="あ" * 101).status_code == 422
    assert _put(client, stock, amount_yen=-1).status_code == 422
    # 掛け金は年金資産（公的年金を除く）だけが持つ
    r = _put(client, stock, monthly_contribution_yen=1000)
    assert r.status_code == 422
    assert "掛け金" in r.json()["detail"]
    assert "年金資産" in r.json()["detail"]
    public = _by_name(client, "pension", "公的年金")
    r = _put(client, public, monthly_contribution_yen=1000)
    assert r.status_code == 422
    assert "年金資産" in r.json()["detail"]
    dc = _by_name(client, "pension", "iDeCo")
    assert _put(
        client, dc, monthly_contribution_yen=-1).status_code == 422


def test_missing_item_is_404(client):
    _view(client)
    r = client.put("/api/v1/asset-items/999999", json={
        "name": "x", "amount_yen": 0, "monthly_contribution_yen": None})
    assert r.status_code == 404
    assert "資産項目" in r.json()["detail"]
    r = client.delete("/api/v1/asset-items/999999")
    assert r.status_code == 404


def test_import_stock_value(client, db):
    seed_stock_holding(db, code="9999", shares=100, price=1000)
    seed_stock_holding(db, code="8888", shares=50, price=2000)
    # 株価未取得の保有は評価額合計に入らない
    seed_stock_holding(db, code="7777", shares=10, price=None)

    r = client.post("/api/v1/asset-items/import-stock-value")
    assert r.status_code == 200, r.text
    stock = _by_name(client, "investing", "株")
    assert stock["amount_yen"] == 100 * 1000 + 50 * 2000
    assert stock["imported_at"] is not None
    assert r.json()["total_yen"] == stock["amount_yen"]

    # 手で直すと取り込み時点は消える
    assert _put(client, stock, amount_yen=123).status_code == 200
    stock = _by_name(client, "investing", "株")
    assert stock["amount_yen"] == 123
    assert stock["imported_at"] is None


def test_import_recreates_missing_stock_item(client, db):
    # #532以降は株を削除できないが、削除可だった頃に消えた既存DB
    # では取り込み先が無い。その場合の作り直しは維持する。
    seed_stock_holding(db, code="9999", shares=10, price=500)
    stock = _by_name(client, "investing", "株")
    db.execute(
        "DELETE FROM asset_items WHERE id = %s", (stock["id"],))
    db.commit()
    r = client.post("/api/v1/asset-items/import-stock-value")
    assert r.status_code == 200, r.text
    stock = _by_name(client, "investing", "株")
    assert stock["amount_yen"] == 5000
    assert _items(client, "investing")[0]["name"] == "株"


def test_assets_page(client):
    stock = _by_name(client, "investing", "株")
    _put(client, stock, amount_yen=1_234_567)
    public = _by_name(client, "pension", "公的年金")
    _put(client, public, amount_yen=150_000)

    r = client.get("/assets")
    assert r.status_code == 200
    html = r.text
    for label in ("運用資産", "現金資産", "年金資産",
                  "株", "投資信託", "銀行預金", "証券会社預入金",
                  "確定拠出年金", "iDeCo", "公的年金"):
        assert label in html
    # 合計は公的年金を除いた額で、除くことが表示上分かる
    assert "1,234,567" in html
    assert "合計に含めません" in html
    assert "65歳時点の受給見込額" in html
    # 公的年金は円／月で入力し、年額換算を添える（Issue #865）
    assert ('aria-label="公的年金の65歳時点の受給見込額（円／月）"'
            in html)
    assert "65歳時点の受給見込額：年額換算" in html
    assert "（小計に含めません）" in html
    assert "年額換算" in html
    assert "1,800,000" in html
    assert ">180</span>万円／年" in html
    # 金額・掛け金・操作の列をまたがず、金額カラム内に収める
    assert 'colspan="3"><div class="cell-flex">' \
        '<label class="asset-field">65歳' not in html
    # 即時保存の説明文は置かない（費用画面とそろえる）
    assert "入力が完了した時点で即時に保存されます" not in html
    assert "掛け金" in html
    # 掛け金は月額（円／月）で表示する
    assert "掛け金（円／月）" in html
    assert "掛け金（円／年）" not in html
    # 取り込みボタンは株の行より上
    assert html.index("保有評価額から取り込む") < html.index('value="株"')
    # 属性ごとの追加（＋）ボタンは対象を明示する
    for label in ("運用資産", "現金資産", "年金資産"):
        assert f"{label}の項目を追加する" in html
    # 保存ボタンは置かない（即時保存）
    assert "資産を保存" not in html


def test_sidebar_has_divider_and_assets_below_candidates(client):
    html = client.get("/assets").text
    candidates = html.index('href="/candidates"')
    divider = html.index("side-divider")
    assets = html.index('href="/assets"')
    settings = html.index('href="/settings"')
    assert candidates < divider < assets < settings
    assert ">資産と収入<" in html


def test_pension_custom_item_has_monthly_contribution(client):
    # 年金資産で追加した任意項目も掛け金（月額）を持てる
    r = client.post("/api/v1/asset-items", json={"category": "pension"})
    assert r.status_code == 201, r.text
    item = r.json()
    # 追加直後でも画面に掛け金欄が出る。公的年金には出ない
    html = client.get("/assets").text
    assert 'aria-label="新しい項目の掛け金（円／月）"' in html
    assert 'aria-label="公的年金の掛け金（円／月）"' not in html
    assert 'aria-label="確定拠出年金の掛け金（円／月）"' in html
    assert 'aria-label="iDeCoの掛け金（円／月）"' in html
    r = _put(client, item, monthly_contribution_yen=5_000)
    assert r.status_code == 200, r.text
    saved = [i for i in _items(client, "pension")
             if i["id"] == item["id"]][0]
    assert saved["monthly_contribution_yen"] == 5_000
    # 現金資産の任意項目には掛け金を設定できない
    r = client.post("/api/v1/asset-items", json={"category": "cash"})
    assert r.status_code == 201, r.text
    r = _put(client, r.json(), monthly_contribution_yen=1000)
    assert r.status_code == 422
    assert "年金資産" in r.json()["detail"]


def test_concurrent_delete_second_raises_not_found():
    # 同じ削除可項目を同時に削除すると、後続はSELECT後に先行削除で
    # 消えてDELETEが0件になる。500（TypeError）ではなく、404に
    # 対応する AssetItemNotFound になること（レビュー推奨(1)）。
    from app.core.assets import AssetItemNotFound, delete_item

    row = {
        "id": 1, "category": "cash", "kind": "custom",
        "name": "新しい項目", "amount_yen": 0,
        "monthly_contribution_yen": None, "imported_at": None,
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

    with pytest.raises(AssetItemNotFound):
        delete_item(_Conn(), row["id"])
