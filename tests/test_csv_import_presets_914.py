"""CSVインポートのカラム設定の名前付き保存（Issue #914）。

株式・投資信託の両方で、カラム対応＋ヘッダ行の有無＋証券会社を
名前をつけて保存し、次回は名前を選んでインポートできる。
名前の重複は種類内のみ不可。初回は名前を入れてインポートが
実行できたときに自動保存し、ファイル単位の失敗では保存しない。
カラムが合わないCSVはインポート前に止めて何も取り込まない。
"""
import io


def _broker(db, name="証券A"):
    db.execute("INSERT INTO brokers(name) VALUES (%s)"
               " ON CONFLICT DO NOTHING", (name,))
    db.commit()
    return name


def _stock(db, code="7203"):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, 'テスト銘柄', '東証', '輸送用機器')"
        " ON CONFLICT DO NOTHING", (code,))
    db.commit()


HOLDINGS_CSV = "コード,口座,平均取得単価,株数\n7203,特定,1000,100\n"
HOLDINGS_MAP = {"code_col": "コード", "account_type_col": "口座",
                "avg_price_col": "平均取得単価", "shares_col": "株数"}
TRUST_CSV = ("銘柄名,口座区分,保有数,基準価額,平均取得単価\n"
             "テストファンド,特定,10000,12000,11000\n")
TRUST_MAP = {"fund_name_col": "銘柄名", "account_type_col": "口座区分",
             "units_col": "保有数", "base_price_col": "基準価額",
             "avg_acquisition_amount_col": "平均取得単価"}


def _import_holdings(client, csv_text=HOLDINGS_CSV, **extra):
    data = {**HOLDINGS_MAP, "broker": "証券A", "has_header": "true",
            **extra}
    return client.post(
        "/api/v1/holdings/import", data=data,
        files={"file": ("h.csv", io.BytesIO(csv_text.encode()),
                        "text/csv")})


def _import_trusts(client, csv_text=TRUST_CSV, **extra):
    data = {**TRUST_MAP, "broker": "証券A", "has_header": "true",
            **extra}
    return client.post(
        "/api/v1/investment-trusts/import", data=data,
        files={"file": ("t.csv", io.BytesIO(csv_text.encode()),
                        "text/csv")})


def _presets(client, kind):
    r = client.get("/api/v1/csv-import-presets", params={"kind": kind})
    assert r.status_code == 200, r.text
    return r.json()


def test_initial_presets_empty(client, db):
    assert _presets(client, "holdings") == []
    assert _presets(client, "investment_trusts") == []


def test_holdings_import_with_name_saves_preset(client, db):
    _broker(db)
    _stock(db)
    r = _import_holdings(client, save_preset_name="いつもの設定")
    assert r.status_code == 200, r.text
    assert r.json()["saved_preset"]["name"] == "いつもの設定"
    presets = _presets(client, "holdings")
    assert len(presets) == 1
    p = presets[0]
    assert p["broker"] == "証券A" and p["has_header"] is True
    assert p["mapping"] == {"code": "コード", "account_type": "口座",
                            "avg_price": "平均取得単価",
                            "shares": "株数"}
    # 投資信託側には出ない（保存先が種類で分かれる）
    assert _presets(client, "investment_trusts") == []


def test_trust_import_with_same_name_as_holdings_ok(client, db):
    _broker(db)
    _stock(db)
    assert _import_holdings(
        client, save_preset_name="共通名").status_code == 200
    r = _import_trusts(client, save_preset_name="共通名")
    assert r.status_code == 200, r.text
    assert len(_presets(client, "investment_trusts")) == 1


def test_duplicate_name_within_kind_rejected_before_import(client, db):
    _broker(db)
    _stock(db)
    assert _import_holdings(
        client, save_preset_name="設定1").status_code == 200
    r = _import_holdings(client, save_preset_name="設定1")
    assert r.status_code == 409, r.text
    assert "設定1" in r.json()["detail"]


def test_file_level_failure_does_not_save(client, db):
    _broker(db)
    _stock(db)
    r = _import_holdings(client, csv_text="別の見出し,口座\n7203,特定\n",
                         save_preset_name="保存されない")
    assert r.status_code == 422, r.text
    assert _presets(client, "holdings") == []


def test_row_failure_still_saves(client, db):
    _broker(db)
    _stock(db)
    csv_text = ("コード,口座,平均取得単価,株数\n"
                "7203,特定,1000,100\n7203,不正な口座,1000,100\n")
    r = _import_holdings(client, csv_text=csv_text,
                         save_preset_name="行失敗あり")
    assert r.status_code == 200, r.text
    assert r.json()["failed"] == 1
    assert len(_presets(client, "holdings")) == 1


def test_mismatch_stops_before_import_with_guidance(client, db):
    _broker(db)
    _stock(db)
    r = _import_holdings(
        client, csv_text="コード,口座\n7203,特定\n")
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert "平均取得単価" in detail and "株数" in detail
    assert "別の設定" in detail or "カラム設定を確認" in detail
    row = db.execute("SELECT count(*) AS n FROM holdings").fetchone()
    assert row["n"] == 0


def test_column_number_out_of_range_listed(client, db):
    _broker(db)
    _stock(db)
    r = client.post(
        "/api/v1/holdings/import",
        data={"code_col": "1", "shares_col": "9",
              "avg_price_col": "3", "broker": "証券A",
              "has_header": "true"},
        files={"file": ("h.csv", io.BytesIO(
            "a,b,c\n7203,特定,1000\n".encode()), "text/csv")})
    assert r.status_code == 422, r.text
    assert "9" in r.json()["detail"]


def test_preset_crud_overwrite_rename_delete(client, db):
    _broker(db)
    _stock(db)
    _import_holdings(client, save_preset_name="設定A")
    _import_holdings(client, save_preset_name="設定B")
    a, b = _presets(client, "holdings")
    # 上書き保存
    r = client.put(f"/api/v1/csv-import-presets/{a['id']}", json={
        "mapping": {"code": "1", "shares": "4", "avg_price": "3"},
        "has_header": False, "broker": "証券A"})
    assert r.status_code == 200, r.text
    assert r.json()["mapping"]["code"] == "1"
    assert r.json()["has_header"] is False
    # 名前変更の重複は409
    r = client.patch(f"/api/v1/csv-import-presets/{a['id']}",
                     json={"name": "設定B"})
    assert r.status_code == 409, r.text
    r = client.patch(f"/api/v1/csv-import-presets/{a['id']}",
                     json={"name": "設定A2"})
    assert r.status_code == 200 and r.json()["name"] == "設定A2"
    # 削除しても保有データは消えない
    r = client.delete(f"/api/v1/csv-import-presets/{a['id']}")
    assert r.status_code == 204, r.text
    assert [p["name"] for p in _presets(client, "holdings")] == ["設定B"]
    row = db.execute("SELECT count(*) AS n FROM holdings").fetchone()
    assert row["n"] >= 1
    assert client.delete(
        f"/api/v1/csv-import-presets/{a['id']}").status_code == 404


def test_save_as_via_post_and_duplicate(client, db):
    _broker(db)
    payload = {"kind": "investment_trusts", "name": "投信設定",
               "mapping": {"fund_name": "銘柄名", "units": "保有数"},
               "has_header": True, "broker": "証券A"}
    r = client.post("/api/v1/csv-import-presets", json=payload)
    assert r.status_code == 201, r.text
    r = client.post("/api/v1/csv-import-presets", json=payload)
    assert r.status_code == 409, r.text
    # 不正な項目キーは422
    bad = {**payload, "name": "別名", "mapping": {"unknown": "x"}}
    assert client.post(
        "/api/v1/csv-import-presets", json=bad).status_code == 422


def test_broker_rename_follows_preset(client, db):
    _broker(db)
    _stock(db)
    _import_holdings(client, save_preset_name="追随設定")
    r = client.put("/api/v1/brokers/証券A", json={"name": "証券B"})
    assert r.status_code == 200, r.text
    assert _presets(client, "holdings")[0]["broker"] == "証券B"


def test_preview_first_row(client, db):
    _broker(db)
    r = client.post(
        "/api/v1/csv-import-presets/preview",
        data={"kind": "holdings",
              "mapping": '{"code": "コード", "shares": "株数"}',
              "has_header": "true"},
        files={"file": ("h.csv", io.BytesIO(
            HOLDINGS_CSV.encode()), "text/csv")})
    assert r.status_code == 200, r.text
    items = {i["field"]: i["value"] for i in r.json()["items"]}
    assert items == {"code": "7203", "shares": "100"}
    # 合わない場合は422で不足を示す
    r = client.post(
        "/api/v1/csv-import-presets/preview",
        data={"kind": "holdings",
              "mapping": '{"code": "無い見出し"}',
              "has_header": "true"},
        files={"file": ("h.csv", io.BytesIO(
            HOLDINGS_CSV.encode()), "text/csv")})
    assert r.status_code == 422
    assert "無い見出し" in r.json()["detail"]


def test_dashboard_has_preset_ui(client, db):
    _broker(db)
    html = client.get("/").text
    assert "保存したカラム設定" in html
    assert "新規に設定する" in html
    assert "カラム設定を確認・変更する" in html
    assert "この設定を保存する名前" in html


def test_preset_survives_broker_delete(client, db):
    # 削除済みの証券会社を指す設定は残し、選択時に選び直しを促す
    # （削除を止める参照にはしない）。
    _broker(db, "消える証券")
    payload = {"kind": "holdings", "name": "残る設定",
               "mapping": {"code": "コード"},
               "has_header": True, "broker": "消える証券"}
    assert client.post(
        "/api/v1/csv-import-presets", json=payload).status_code == 201
    assert client.delete(
        "/api/v1/brokers/消える証券").status_code == 204
    presets = _presets(client, "holdings")
    assert presets[0]["broker"] == "消える証券"
