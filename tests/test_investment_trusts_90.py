"""Issue #90: 保有銘柄一覧の投資信託の表の仕様テスト。

仕様は Issue #90 のコメント（ろじさん決定・モック合意済み）が正。
- 対象は非上場の一般投資信託。手入力＋CSV取り込みのみで自動取得しない。
- 別メニューではなく保有銘柄一覧に株式と投資信託の2つの表を置き、
  カードは上部の共通の場所に株式評価額・投資信託評価額・損益合計額・
  年間分配金予想等のKPIを一覧化する。表はファンド／証券会社／
  保有口数／基準価額／評価額／平均取得額／損益／分配金／
  データ更新日。
- 表の分配金は毎月分配される額、カードはその合計×12。
- 評価額＝口数×基準価額（1万口あたり）÷10,000、損益＝評価額−
  （口数×平均取得額（1万口あたり）÷10,000）。平均取得額は
  CSVの平均取得単価を直接入れる（Issue #653 補足2）。
- CSVは列番号かヘッダ名で対応付け、失敗行と理由を返す。
- 資産画面の「保有評価額から取り込む」で投資信託の評価額合計も
  資産項目「投資信託」へ取り込む（時点記録・差額表示つき）。
- 表のソートは他画面と統一（サーバ側ソート・行フラグメント）。
- Issue #655 でCSVの列対応付けから分配金の取扱い・分配金・
  データ更新日を外し、データ更新日は投入日を自動設定する。
  詳細は tests/test_trust_import_inputs_655.py が正。
- Issue #657 で分配金の取扱い・分配金は初期値（受取・0円）で
  埋めず空（null）で登録する。詳細は
  tests/test_trust_empty_distribution_657.py が正。
"""

import io

from conftest import freeze_investment_trust_time

BROKER = "テスト証券"
BROKER2 = "サンプル証券"


def _seed_brokers(db):
    for name in (BROKER, BROKER2):
        db.execute("INSERT INTO brokers(name) VALUES (%s)", (name,))
    db.commit()


def _payload(**overrides):
    payload = {
        "fund_name": "テスト全世界株式ファンド",
        "broker": BROKER,
        "units": 123456,
        "base_price_yen": 20000,
        "avg_acquisition_amount_yen": 16200,
        "monthly_distribution_yen": 1000,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    r = client.post("/api/v1/investment-trusts", json=_payload(**overrides))
    assert r.status_code == 201, r.text
    return r.json()


def test_create_list_totals_and_calculation(client, db):
    _seed_brokers(db)
    item = _create(client)
    # 評価額 = 123456 * 20000 / 10000 = 246912、
    # 損益 = 246912 - round(123456 * 16200 / 10000) = 46913
    assert item["evaluation_amount_yen"] == 246912
    assert item["profit_yen"] == 46913
    _create(client, fund_name="テスト債券ファンド", broker=BROKER2,
            units=10000, base_price_yen=10000,
            avg_acquisition_amount_yen=12000, monthly_distribution_yen=500)
    r = client.get("/api/v1/investment-trusts")
    assert r.status_code == 200, r.text
    view = r.json()
    assert len(view["items"]) == 2
    assert view["evaluation_total_yen"] == 246912 + 10000
    assert view["profit_total_yen"] == 46913 - 2000
    # 年間分配金予想 = 毎月分配の合計 * 12
    assert view["annual_distribution_yen"] == (1000 + 500) * 12


def test_evaluation_rounds_to_yen(client, db):
    _seed_brokers(db)
    # 1口 * 15000円 / 10000 = 1.5円 -> 2円（四捨五入）
    item = _create(client, units=1, base_price_yen=15000,
                   avg_acquisition_amount_yen=0, monthly_distribution_yen=0)
    assert item["evaluation_amount_yen"] == 2


def test_update_and_delete(client, db, monkeypatch):
    _seed_brokers(db)
    today = freeze_investment_trust_time(monkeypatch)
    item = _create(client)
    r = client.put(f"/api/v1/investment-trusts/{item['id']}",
                   json=_payload(units=200000, base_price_yen=21000))
    assert r.status_code == 200, r.text
    assert r.json()["evaluation_amount_yen"] == 420000
    # データ更新日の入力は無く、保存時に当日が入る（#655）
    assert r.json()["base_date"] == today
    r = client.delete(f"/api/v1/investment-trusts/{item['id']}")
    assert r.status_code == 204, r.text
    assert client.get("/api/v1/investment-trusts").json()["items"] == []
    r = client.delete(f"/api/v1/investment-trusts/{item['id']}")
    assert r.status_code == 404


def test_duplicate_fund_and_broker_rejected(client, db):
    _seed_brokers(db)
    # 口座区分・取扱いの両方が設定されている場合のみ同じ
    # 組み合わせの重複を弾く（#657。口座区分未設定は弾かない）
    _create(client, account_type="特定", distribution_course="受取")
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(account_type="特定",
                                  distribution_course="受取"))
    assert r.status_code == 409, r.text
    # 同じファンドでも証券会社が違えば登録できる
    _create(client, broker=BROKER2)


def test_unregistered_broker_and_validation(client, db):
    _seed_brokers(db)
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(broker="未登録証券"))
    assert r.status_code == 422, r.text
    assert "設定画面" in r.json()["detail"]
    for overrides in ({"units": -1}, {"base_price_yen": -1},
                      {"avg_acquisition_amount_yen": -1},
                      {"monthly_distribution_yen": -1},
                      {"fund_name": "  "}):
        r = client.post("/api/v1/investment-trusts",
                        json=_payload(**overrides))
        assert r.status_code == 422, (overrides, r.text)


def _import(client, csv_text, **form):
    data = {
        "broker": BROKER,
        "has_header": "true",
        "fund_name_col": "ファンド名",
        "units_col": "保有口数",
        "base_price_col": "基準価額",
        "avg_acquisition_amount_col": "平均取得額",
    }
    data.update(form)
    return client.post(
        "/api/v1/investment-trusts/import", data=data,
        files={"file": ("trusts.csv", io.BytesIO(csv_text.encode()),
                        "text/csv")})


def test_csv_import_by_header_with_failures(client, db, monkeypatch):
    _seed_brokers(db)
    today = freeze_investment_trust_time(monkeypatch)
    csv_text = (
        "ファンド名,保有口数,基準価額,平均取得額\n"
        "テスト全世界株式ファンド,\"123,456\",20000,16200\n"
        ",10000,10000,10000\n"
        "壊れたファンド,abc,10000,10000\n"
    )
    r = _import(client, csv_text)
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["imported"] == 1
    assert result["failed"] == 2
    assert result["header_skipped"] is True
    assert [f["row"] for f in result["failures"]] == [3, 4]
    assert all(f["reason"] for f in result["failures"])
    items = client.get("/api/v1/investment-trusts").json()["items"]
    assert len(items) == 1
    assert items[0]["units"] == 123456
    # データ更新日はCSVではなく投入日（#655）。分配金の取扱い・
    # 分配金は初期値で埋めず空（#657）
    assert items[0]["base_date"] == today
    assert items[0]["distribution_course"] is None
    assert items[0]["monthly_distribution_yen"] is None


def test_csv_import_by_column_number_updates_existing(
        client, db, monkeypatch):
    _seed_brokers(db)
    today = freeze_investment_trust_time(monkeypatch)
    item = _create(client)
    db.execute(
        "UPDATE investment_trusts SET base_date = %s WHERE id = %s",
        ("2020-01-01", item["id"]))
    db.commit()
    # ヘッダなし・列番号指定。既存（ファンド×証券会社×口座区分）は
    # 上書き更新する。
    csv_text = "テスト全世界株式ファンド,200000,21000\n"
    r = _import(client, csv_text, has_header="false",
                fund_name_col="1", units_col="2", base_price_col="3",
                avg_acquisition_amount_col="")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1
    assert r.json()["header_skipped"] is False
    items = client.get("/api/v1/investment-trusts").json()["items"]
    assert len(items) == 1
    assert items[0]["units"] == 200000
    assert items[0]["evaluation_amount_yen"] == 420000
    # 対応付けの無い平均取得額と、CSVで上書きしない分配金は
    # 既存値を保つ。データ更新日は投入日になる（#655）
    assert items[0]["avg_acquisition_amount_yen"] == 16200
    assert items[0]["monthly_distribution_yen"] == 1000
    assert items[0]["base_date"] == today


def test_csv_import_new_row_missing_required_columns_fails(client, db):
    _seed_brokers(db)
    csv_text = "ファンド名\n新規ファンド\n"
    r = _import(client, csv_text, units_col="", base_price_col="",
                avg_acquisition_amount_col="")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 0
    assert r.json()["failed"] == 1


def test_page_and_server_side_sort(client, db):
    _seed_brokers(db)
    _create(client)
    _create(client, fund_name="テスト債券ファンド", units=10000,
            base_price_yen=10000, avg_acquisition_amount_yen=12000,
            monthly_distribution_yen=500)
    # 別画面・別メニューは作らず、保有銘柄一覧に2つの表を置く
    assert client.get("/investment-trusts").status_code == 404
    r = client.get("/")
    assert r.status_code == 200, r.text
    html = r.text
    assert 'href="/investment-trusts"' not in html
    for text in ("株式", "投資信託", "投資信託の追加",
                 "投資信託のインポート", "ファンド", "証券会社",
                 "保有口数", "基準価額", "データ更新日", "評価額",
                 "平均取得額", "損益額", "分配金", "分配金の取扱い",
                 "テスト全世界株式ファンド", "テスト債券ファンド"):
        assert text in html, text
    # KPIカードはサマリー最上段（#1021）。
    summary = client.get("/summary").text
    for text in ("保有株 評価額合計", "投資信託 評価額合計",
                 "損益合計額", "年間分配金予想"):
        assert text in summary, text
    assert 'class="sortable' in html
    assert "data-sort=" in html
    # サーバ側ソート：評価額の降順で大きい方が先に来る
    r = client.get("/investment-trusts/rows",
                   params={"sort": "evaluation_amount_yen", "dir": "desc"})
    assert r.status_code == 200, r.text
    assert r.text.index("テスト全世界株式ファンド") < r.text.index(
        "テスト債券ファンド")
    r = client.get("/investment-trusts/rows",
                   params={"sort": "evaluation_amount_yen", "dir": "asc"})
    assert r.text.index("テスト債券ファンド") < r.text.index(
        "テスト全世界株式ファンド")


def test_assets_import_includes_investment_trusts(client, db):
    _seed_brokers(db)
    _create(client)  # 評価額 246912
    r = client.post("/api/v1/asset-items/import-stock-value")
    assert r.status_code == 200, r.text
    view = r.json()
    investing = next(c for c in view["categories"]
                     if c["key"] == "investing")
    trust = next(i for i in investing["items"]
                 if i["kind"] == "investment_trust")
    assert trust["amount_yen"] == 246912
    assert trust["imported_at"] is not None
    assert view["investment_trust_value_diff_yen"] == 0
    # 手で金額を直すと取り込み時点が消え、差額が出る
    r = client.put(f"/api/v1/asset-items/{trust['id']}", json={
        "name": trust["name"], "amount_yen": 240000,
        "monthly_contribution_yen": None})
    assert r.status_code == 200, r.text
    assert r.json()["item"]["imported_at"] is None
    assert r.json()["investment_trust_value_diff_yen"] == 6912


def test_broker_rename_propagates(client, db):
    _seed_brokers(db)
    _create(client)
    r = client.put(f"/api/v1/brokers/{BROKER}",
                   json={"name": "改名テスト証券"})
    assert r.status_code == 200, r.text
    items = client.get("/api/v1/investment-trusts").json()["items"]
    assert items[0]["broker"] == "改名テスト証券"


def test_update_not_found_and_duplicate(client, db):
    _seed_brokers(db)
    item = _create(client, account_type="特定",
                   distribution_course="受取")
    _create(client, fund_name="テスト債券ファンド",
            account_type="特定", distribution_course="受取")
    r = client.put("/api/v1/investment-trusts/999999", json=_payload(
        fund_name="存在しないファンド"))
    assert r.status_code == 404, r.text
    # 同じ口座区分・取扱いへの変更で重複する場合は弾く（#657）
    r = client.put(f"/api/v1/investment-trusts/{item['id']}",
                   json=_payload(fund_name="テスト債券ファンド",
                                 account_type="特定",
                                 distribution_course="受取"))
    assert r.status_code == 409, r.text


def test_csv_import_format_errors(client, db):
    _seed_brokers(db)
    # ヘッダに無い列名はファイル全体のエラー
    r = _import(client, "ファンド名\n新規ファンド\n",
                units_col="無い列")
    assert r.status_code == 422, r.text
    # ファンド名の列指定が空
    r = _import(client, "ファンド名\n新規ファンド\n", fund_name_col="")
    assert r.status_code == 422, r.text
    # 証券会社未指定
    r = _import(client, "ファンド名\n新規ファンド\n", broker="")
    assert r.status_code == 422, r.text
    # 読み取れないエンコーディング
    r = client.post(
        "/api/v1/investment-trusts/import",
        data={"broker": BROKER, "fund_name_col": "1"},
        files={"file": ("x.csv", io.BytesIO(b"\xff\xfe\x00\x01"),
                        "text/csv")})
    assert r.status_code == 422, r.text


def test_csv_import_row_value_errors(client, db):
    _seed_brokers(db)
    csv_text = (
        "ファンド名,保有口数,基準価額,平均取得額\n"
        "負のファンド,-1,10000,10000\n"
        "平均取得額が壊れたファンド,10000,10000,abc\n"
        + "あ" * 201 + ",10000,10000,10000\n"
        "小数基準価額ファンド,10000,10000.5,9000\n"
    )
    r = _import(client, csv_text)
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1
    assert r.json()["failed"] == 3
    items = client.get("/api/v1/investment-trusts").json()["items"]
    assert items[0]["base_price_yen"] == 10000.5
    assert items[0]["evaluation_amount_yen"] == 10001


def test_assets_import_recreates_missing_trust_item(client, db):
    _seed_brokers(db)
    _create(client)
    client.get("/api/v1/asset-items")  # 初期項目を用意する
    db.execute("DELETE FROM asset_items"
               " WHERE kind = 'investment_trust'")
    db.commit()
    # 項目が無い間は差額を表示しない
    view = client.get("/api/v1/asset-items").json()
    assert view["investment_trust_value_diff_yen"] is None
    r = client.post("/api/v1/asset-items/import-stock-value")
    assert r.status_code == 200, r.text
    investing = next(c for c in r.json()["categories"]
                     if c["key"] == "investing")
    names = [i["name"] for i in investing["items"]]
    assert names[:2] == ["株", "投資信託"]
    trust = investing["items"][1]
    assert trust["amount_yen"] == 246912
    # 取り込み先のため削除できない
    r = client.delete(f"/api/v1/asset-items/{trust['id']}")
    assert r.status_code == 409, r.text
    assert "取り込み先" in r.json()["detail"]


def test_account_type_column_and_uniqueness(client, db):
    _seed_brokers(db)
    item = _create(client, account_type="NISA",
                   distribution_course="受取")
    assert item["account_type"] == "NISA"
    # 同じファンド×証券会社でも口座区分が違えば別行で持てる
    _create(client, account_type="特定", distribution_course="受取")
    # 同じ口座区分・同じ取扱いは重複として弾く（#657）
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(account_type="NISA",
                                  distribution_course="受取"))
    assert r.status_code == 409, r.text
    # 口座区分は証券会社の記載のまま保持する（#659。
    # 許可リスト外の表記も弾かず・未設定に寄せない）
    item = _create(client, fund_name="別ファンド",
                   account_type="一般口座")
    assert item["account_type"] == "一般口座"
    # 省略時は空（#657補足。初期値で埋めない）
    item = _create(client, fund_name="省略ファンド")
    assert item["account_type"] is None
    html = client.get("/").text
    assert "口座区分" in html
    assert 'data-sort="account_type"' in html


def test_monex_shift_jis_csv(client, db, monkeypatch):
    _seed_brokers(db)
    today = freeze_investment_trust_time(monkeypatch)
    header = ("日付,時間,銘柄名,口座区分,預り区分,基準価額,"
              "分配金の取扱い,保有数,うちマル優,発注数,移動数,"
              "平均取得単価,概算評価額,概算評価損益")
    row = ("2026/12/20,15:00,テスト全世界株式ファンド,NISA,預り,"
           "\"20,000\",再投資,\"123,456\",0,0,0,\"16,200\",246912,46912")
    row2 = ("2026/12/20,15:00,テスト債券ファンド,,預り,"
            "10000,受取,10000,0,0,0,12000,10000,-2000")
    csv_bytes = (header + "\n" + row + "\n" + row2 + "\n").encode("cp932")
    r = client.post(
        "/api/v1/investment-trusts/import",
        data={
            "broker": BROKER, "has_header": "true",
            "fund_name_col": "銘柄名", "account_type_col": "口座区分",
            "units_col": "保有数", "base_price_col": "基準価額",
            "avg_acquisition_amount_col": "平均取得単価",
        },
        files={"file": ("monex.csv", io.BytesIO(csv_bytes),
                        "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0
    items = {i["fund_name"]: i for i in
             client.get("/api/v1/investment-trusts").json()["items"]}
    fund = items["テスト全世界株式ファンド"]
    assert fund["account_type"] == "NISA"
    assert fund["units"] == 123456
    # 日付列は取り込まず、データ更新日は投入日（#655）
    assert fund["base_date"] == today
    # 平均取得単価を平均取得額として直接入れる
    assert fund["avg_acquisition_amount_yen"] == 16200
    # 分配金の取扱いの列は取り込まず、新規行は空（#655・#657）
    assert fund["distribution_course"] is None
    # 分配金の列も取り込まないため新規行は空
    assert fund["monthly_distribution_yen"] is None
    # 口座区分が空の行は未設定（#657補足）
    assert items["テスト債券ファンド"]["account_type"] is None
    assert items["テスト債券ファンド"]["avg_acquisition_amount_yen"] == 12000
    assert items["テスト債券ファンド"]["distribution_course"] is None
    assert items["テスト債券ファンド"]["monthly_distribution_yen"] is None


def test_csv_unknown_account_type_imports_as_raw(client, db):
    # #659: 固定の許可リストに一致しない口座区分も、失敗行に
    # せず未設定にも寄せず、CSVの文字列のまま取り込む
    # （#657補足の「未設定で取り込む」は置き換わった）
    _seed_brokers(db)
    csv_text = ("ファンド名,口座区分,保有口数,基準価額,平均取得額\n"
                "テストファンド,一般口座,10000,10000,10000\n")
    r = _import(client, csv_text, account_type_col="口座区分")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = client.get("/api/v1/investment-trusts").json()["items"]
    assert items[0]["account_type"] == "一般口座"
