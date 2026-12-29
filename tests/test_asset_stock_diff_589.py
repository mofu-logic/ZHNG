"""Issue #589: 資産画面「株」と現在の保有評価額合計との差の仕様テスト。

仕様（確定）:
- 差 = 現在の保有評価額合計（既存 holdings_value_yen と同じ定義:
  最新株価×保有株数、株価未取得は除く、四捨五入）
  − 資産項目「株」の金額。
- asset_view の戻り値に stock_value_diff_yen として含め、画面と
  API（GET・更新・取り込みの応答）で共通に使う。
- 表示は運用資産節の取り込み2行表示（「保有評価額から取り込む」
  ボタンの下、株の行より上）に符号付き円で出す。文言は
  「現在の保有評価額との差：+X円」の形（負は -X円、0は 0円）。
  金額は3桁区切り。
- 株項目が無い場合は差なし（None）で、画面では「―」と表示する
  （Issue #825。2行の形を保つ）。
- 株価未取得の保有が除かれる点は既存定義どおりで、新しい注記は
  足さない。
"""

from tests.conftest import seed_stock_holding


def _view(client):
    r = client.get("/api/v1/asset-items")
    assert r.status_code == 200, r.text
    return r.json()


def _stock(client):
    for cat in _view(client)["categories"]:
        if cat["key"] == "investing":
            for item in cat["items"]:
                if item["kind"] == "stock":
                    return item
    raise AssertionError("株 not found in investing")


def _set_stock_amount(client, amount_yen):
    stock = _stock(client)
    r = client.put(f"/api/v1/asset-items/{stock['id']}", json={
        "name": stock["name"],
        "amount_yen": amount_yen,
        "monthly_contribution_yen": stock["monthly_contribution_yen"],
    })
    assert r.status_code == 200, r.text
    return r


def test_positive_diff_excludes_unpriced_holdings(client, db):
    # 保有評価額合計 = 100×1,000 + 50×2,000 = 200,000円。
    # 株価未取得の保有は合計に入らない（既存定義どおり）。
    seed_stock_holding(db, code="9999", shares=100, price=1000)
    seed_stock_holding(db, code="8888", shares=50, price=2000)
    seed_stock_holding(db, code="7777", shares=10, price=None)
    _set_stock_amount(client, 150_000)

    # asset_view（画面とAPI共通の戻り値）に差が入る
    from app.core.assets import asset_view
    assert asset_view(db)["stock_value_diff_yen"] == 50_000
    assert _view(client)["stock_value_diff_yen"] == 50_000

    html = client.get("/assets").text
    assert 'id="asset-stock-diff">+50,000円<' in html
    # 運用資産節の取り込み行（ボタンの近く、株の行より上）に出す
    assert (html.index("保有評価額から取り込む")
            < html.index("現在の保有評価額との差：")
            < html.index('value="株"'))


def test_negative_diff(client, db):
    # 保有評価額合計 100,000円に対し株が 123,456円なら差は負。
    seed_stock_holding(db, code="9999", shares=100, price=1000)
    _set_stock_amount(client, 123_456)

    assert _view(client)["stock_value_diff_yen"] == -23_456
    html = client.get("/assets").text
    assert 'id="asset-stock-diff">-23,456円<' in html


def test_zero_diff_after_import(client, db):
    # 取り込んだ直後は保有評価額合計と株が一致し、差は符号なしの0円。
    seed_stock_holding(db, code="9999", shares=100, price=1000)
    _set_stock_amount(client, 1)

    r = client.post("/api/v1/asset-items/import-stock-value")
    assert r.status_code == 200, r.text
    assert r.json()["stock_value_diff_yen"] == 0
    assert _view(client)["stock_value_diff_yen"] == 0

    html = client.get("/assets").text
    assert 'id="asset-stock-diff">0円<' in html
    assert 'id="asset-stock-diff">+0円<' not in html
    assert 'id="asset-stock-diff">-0円<' not in html
    # 取り込み時点の近く（取り込み行）に出る
    assert (html.index("保有評価額から取り込む")
            < html.index("現在の保有評価額との差：")
            < html.index('value="株"'))


def test_diff_rounds_holdings_value_like_holdings_value_yen(client, db):
    # 円未満は四捨五入する既存定義どおり: 3株×1,000.5円 = 3,001.5円
    # → 3,002円。株が 3,000円なら差は +2円。
    seed_stock_holding(db, code="9999", shares=3, price=1000.5)
    _set_stock_amount(client, 3_000)

    assert _view(client)["stock_value_diff_yen"] == 2
    html = client.get("/assets").text
    assert 'id="asset-stock-diff">+2円<' in html


def test_no_holdings_diff_is_negative_stock_amount(client, db):
    # 保有が無ければ保有評価額合計は0円で、差は株の金額の負数になる。
    _set_stock_amount(client, 10_000)

    assert _view(client)["stock_value_diff_yen"] == -10_000
    html = client.get("/assets").text
    assert 'id="asset-stock-diff">-10,000円<' in html


def test_missing_stock_item_has_no_diff(client, db):
    # 株項目が無い場合（削除可だった頃に消えた既存DB）は差なし。
    seed_stock_holding(db, code="9999", shares=100, price=1000)
    stock = _stock(client)
    db.execute("DELETE FROM asset_items WHERE id = %s", (stock["id"],))
    db.commit()

    from app.core.assets import asset_view
    assert asset_view(db)["stock_value_diff_yen"] is None
    assert _view(client)["stock_value_diff_yen"] is None

    html = client.get("/assets").text
    # 項目が無くても行は消えず、差は「―」になる（Issue #825）
    assert "現在の保有評価額との差：" in html
    assert 'id="asset-stock-diff">―<' in html


def test_update_response_carries_updated_diff(client, db):
    # 即時保存の更新応答にも更新後の差が入り、画面を再表示しなくても
    # 小計・合計と同じくその場で差を更新できる。
    seed_stock_holding(db, code="9999", shares=100, price=1000)

    r = _set_stock_amount(client, 90_000)
    assert r.json()["stock_value_diff_yen"] == 10_000

    html = client.get("/assets").text
    # 画面側が更新応答の差を使って表示を更新する配線がある
    assert "stock_value_diff_yen" in html
