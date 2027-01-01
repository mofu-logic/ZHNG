"""Issue #655: 投資信託CSV取り込みの入力項目を減らす。

仕様（ろじさん決定 2026-12-23）:
- CSVインポート画面・列対応付けから「分配金の取扱いの列」
  「分配金の列」「データ更新日の列」を外す。
- 再インポートで既存行の分配金の取扱い・分配金を上書きしない。
  突き合わせはファンド名×証券会社×口座区分（取扱いは使わない）。
- 同じキー行がCSV内に複数ある場合、1回の取り込みで同じ既存行を
  二重更新せず、未更新の既存行へ順に対応付ける。対応する既存行が
  無ければ新規登録する。
- データ更新日は入力項目を外し、投入日（当日、JST）を自動設定
  する。表の表示列は残す。個別入力・編集でも入力項目は無く、
  保存時に当日を設定する。
- 画面仕様等の記述も追随する。

個別入力・編集の分配金の取扱い・分配金は従来どおり入力できる
（外すのはCSVの列対応付けとデータ更新日の入力だけ）。

Issue #657 で新規登録の初期値が変わった: 分配金の取扱い・
分配金は初期値（受取・0円）で埋めず空（null）で登録し、
同じキー行は空のまま複数行として登録・対応付けできる。
受取・再投資の両方が既存でも、対応する既存行が無い行は
空の新規行として登録する（失敗行にしない）。詳細は
tests/test_trust_empty_distribution_657.py が正。
"""

import io
import re
from pathlib import Path

from conftest import freeze_investment_trust_time

REPO_ROOT = Path(__file__).resolve().parent.parent
BROKER = "テスト証券"
FUND = "テスト全世界株式ファンド"


def _seed_broker(db):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (BROKER,))
    db.commit()


def _payload(**overrides):
    payload = {
        "fund_name": FUND,
        "broker": BROKER,
        "account_type": "特定",
        "distribution_course": "受取",
        "units": 10000,
        "base_price_yen": 20000,
        "avg_acquisition_amount_yen": 16200,
        "monthly_distribution_yen": 1000,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(**overrides))
    assert r.status_code == 201, r.text
    return r.json()


def _items(client):
    r = client.get("/api/v1/investment-trusts")
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _by_course(client):
    return {i["distribution_course"]: i for i in _items(client)}


def _set_base_date(db, item_id, value="2020-01-01"):
    db.execute(
        "UPDATE investment_trusts SET base_date = %s WHERE id = %s",
        (value, item_id))
    db.commit()


def _import(client, csv_text, **form):
    data = {
        "broker": BROKER,
        "has_header": "true",
        "fund_name_col": "ファンド名",
        "account_type_col": "口座区分",
        "units_col": "保有口数",
        "base_price_col": "基準価額",
        "avg_acquisition_amount_col": "平均取得額",
    }
    data.update(form)
    return client.post(
        "/api/v1/investment-trusts/import", data=data,
        files={"file": ("trusts.csv",
                        io.BytesIO(csv_text.encode()),
                        "text/csv")})


def _csv(*rows):
    header = "ファンド名,口座区分,保有口数,基準価額,平均取得額"
    return "\n".join([header, *rows]) + "\n"


def _row(units, account_type="特定", fund=FUND):
    return f"{fund},{account_type},{units},21000,17000"


# ------------------------------------------------------ 画面の入力項目

def test_import_dialog_has_no_removed_column_inputs(client, db):
    _seed_broker(db)
    page = client.get("/").text
    dialog = re.search(
        r"id=\"trust-import-dialog\".*?</dialog>", page, re.S)
    assert dialog, "投資信託のインポートダイアログが見つからない"
    body = dialog.group(0)
    for label in ("分配金の取扱いの列", "分配金の列",
                  "データ更新日の列"):
        assert label not in body, label
    for name in ("distribution_course_col",
                 "monthly_distribution_col", "base_date_col"):
        assert f'name="{name}"' not in body, name
    # 残る列対応付けは従来どおり
    for label in ("ファンド名の列", "口座区分の列", "保有口数の列",
                  "基準価額の列", "平均取得額の列"):
        assert label in body, label


def test_edit_dialog_has_no_base_date_input_but_keeps_distribution(
        client, db):
    _seed_broker(db)
    page = client.get("/").text
    dialog = re.search(
        r"id=\"trust-edit-dialog\".*?</dialog>", page, re.S)
    assert dialog, "投資信託の追加ダイアログが見つからない"
    body = dialog.group(0)
    assert 'name="base_date"' not in body
    assert "データ更新日 <input" not in body
    # 分配金の取扱い・分配金は個別入力では従来どおり入力できる
    assert 'name="distribution_course"' in body
    assert 'name="monthly_distribution_yen"' in body


def test_table_still_shows_distribution_and_base_date_columns(
        client, db):
    _seed_broker(db)
    page = client.get("/").text
    table = re.search(
        r"id=\"investment-trusts\".*?</thead>", page, re.S)
    assert table, "投資信託の表が見つからない"
    headers = re.findall(r"<th[^>]*>([^<]*)</th>", table.group(0))
    assert headers == [
        "ファンド", "証券会社", "口座区分", "分配金の取扱い",
        "保有口数", "基準価額", "評価額", "平均取得額", "損益額",
        "分配金", "データ更新日", ""]  # 最後は操作列


# ------------------------------------------- 個別入力のデータ更新日

def test_create_without_base_date_sets_today_jst(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    item = _create(client)
    assert item["base_date"] == today


def test_create_ignores_supplied_base_date(client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    # 旧クライアントが送っても、入力値ではなく当日が入る
    item = _create(client, base_date="2020-01-01")
    assert item["base_date"] == today


def test_update_without_base_date_sets_today_jst(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    item = _create(client)
    _set_base_date(db, item["id"])
    r = client.put(f"/api/v1/investment-trusts/{item['id']}",
                   json=_payload(units=20000))
    assert r.status_code == 200, r.text
    assert r.json()["units"] == 20000
    assert r.json()["base_date"] == today


def test_update_ignores_supplied_base_date(client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    item = _create(client)
    _set_base_date(db, item["id"])
    r = client.put(f"/api/v1/investment-trusts/{item['id']}",
                   json=_payload(base_date="2020-01-01"))
    assert r.status_code == 200, r.text
    assert r.json()["base_date"] == today


# ------------------------------------------------- CSV新規登録は空

def test_import_new_row_empty_course_distribution_and_date(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    # CSV内に取扱い・分配金・日付の列があっても対応付けは無いので
    # 読まない。新規行は取扱い・分配金とも空（#657）、
    # データ更新日は当日。
    csv_text = (
        "ファンド名,口座区分,分配金の取扱い,保有口数,基準価額,"
        "日付,平均取得額,分配金\n"
        f"{FUND},特定,再投資,10000,20000,2020/01/01,16200,9999\n")
    r = _import(client, csv_text)
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    assert r.json()["failed"] == 0, r.json()
    item = _items(client)[0]
    assert item["distribution_course"] is None
    assert item["monthly_distribution_yen"] is None
    assert item["base_date"] == today


def test_import_ignores_removed_mapping_parameters(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    # 旧クライアントが外れた列対応付けを送っても値は使わない
    csv_text = (
        "ファンド名,口座区分,分配金の取扱い,保有口数,基準価額,"
        "日付,平均取得額,分配金\n"
        f"{FUND},特定,再投資,10000,20000,2020/01/01,16200,9999\n")
    r = _import(
        client, csv_text,
        distribution_course_col="分配金の取扱い",
        base_date_col="日付",
        monthly_distribution_col="分配金")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    item = _items(client)[0]
    assert item["distribution_course"] is None
    assert item["monthly_distribution_yen"] is None
    assert item["base_date"] == today


# ------------------------------------------- 再インポートで上書きしない

def test_reimport_preserves_course_and_distribution(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    # 既存は再投資・分配金777円。突き合わせに取扱いを使わないので
    # この行が更新され、取扱い・分配金は変わらない。
    item = _create(client, distribution_course="再投資",
                   monthly_distribution_yen=777)
    _set_base_date(db, item["id"])
    r = _import(client, _csv(_row(20000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    items = _items(client)
    assert len(items) == 1
    assert items[0]["id"] == item["id"]
    assert items[0]["units"] == 20000
    assert items[0]["base_price_yen"] == 21000
    assert items[0]["avg_acquisition_amount_yen"] == 17000
    assert items[0]["distribution_course"] == "再投資"
    assert items[0]["monthly_distribution_yen"] == 777
    assert items[0]["base_date"] == today


def test_reimport_sets_base_date_even_without_price_column(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    item = _create(client, monthly_distribution_yen=777)
    _set_base_date(db, item["id"])
    # 口数だけの更新でもデータ更新日は投入日になる
    r = _import(client, _csv(_row(20000)),
                base_price_col="", avg_acquisition_amount_col="")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    updated = _items(client)[0]
    assert updated["units"] == 20000
    assert updated["base_price_yen"] == 20000  # 既存値を保つ
    assert updated["monthly_distribution_yen"] == 777
    assert updated["base_date"] == today


def test_import_matches_by_account_type(client, db, monkeypatch):
    _seed_broker(db)
    freeze_investment_trust_time(monkeypatch)
    _create(client, account_type="特定",
            monthly_distribution_yen=777)
    # 口座区分が違えば別のキー。新規行として空で登録する（#657）
    r = _import(client, _csv(_row(20000, account_type="NISA")))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    items = {i["account_type"]: i for i in _items(client)}
    assert items["特定"]["units"] == 10000
    assert items["特定"]["monthly_distribution_yen"] == 777
    assert items["NISA"]["units"] == 20000
    assert items["NISA"]["distribution_course"] is None
    assert items["NISA"]["monthly_distribution_yen"] is None


# ------------------------------------- 同じキー行が複数ある場合の対応付け

def test_import_two_rows_update_both_existing_courses_in_order(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    receive = _create(client, distribution_course="受取",
                      monthly_distribution_yen=100)
    reinvest = _create(client, distribution_course="再投資",
                       monthly_distribution_yen=200)
    _set_base_date(db, receive["id"])
    _set_base_date(db, reinvest["id"])
    # 1行目→未更新の既存行、2行目→残りの既存行。同じ行を
    # 二重更新しない。
    r = _import(client, _csv(_row(10000), _row(20000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = _by_course(client)
    assert items["受取"]["units"] == 10000
    assert items["受取"]["monthly_distribution_yen"] == 100
    assert items["再投資"]["units"] == 20000
    assert items["再投資"]["monthly_distribution_yen"] == 200
    assert items["受取"]["base_date"] == today
    assert items["再投資"]["base_date"] == today


def test_import_second_row_creates_empty_row_after_receive(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    _create(client, distribution_course="受取",
            monthly_distribution_yen=100)
    # 1行目は既存の受取を更新、2行目は対応する既存行が無いので
    # 空のまま新規登録する（#657。再投資を割り当てない）
    r = _import(client, _csv(_row(10000), _row(20000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = _by_course(client)
    assert items["受取"]["units"] == 10000
    assert items["受取"]["monthly_distribution_yen"] == 100
    assert items[None]["units"] == 20000
    assert items[None]["monthly_distribution_yen"] is None
    assert items[None]["base_date"] == today


def test_import_second_row_creates_empty_row_after_reinvest(
        client, db, monkeypatch):
    _seed_broker(db)
    freeze_investment_trust_time(monkeypatch)
    _create(client, distribution_course="再投資",
            monthly_distribution_yen=200)
    # 1行目は既存の再投資を更新、2行目は空のまま新規登録する
    r = _import(client, _csv(_row(10000), _row(20000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = _by_course(client)
    assert items["再投資"]["units"] == 10000
    assert items["再投資"]["monthly_distribution_yen"] == 200
    assert items[None]["units"] == 20000
    assert items[None]["monthly_distribution_yen"] is None


def test_import_two_rows_without_existing_create_empty_rows(
        client, db, monkeypatch):
    _seed_broker(db)
    today = freeze_investment_trust_time(monkeypatch)
    # 既存が無ければ両行とも空のまま複数行として新規登録する
    # （#657。1行目で作った行を2行目で上書きしない）
    r = _import(client, _csv(_row(10000), _row(20000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = _items(client)
    assert len(items) == 2
    assert {i["units"] for i in items} == {10000, 20000}
    assert all(i["distribution_course"] is None for i in items)
    assert all(i["monthly_distribution_yen"] is None for i in items)
    assert all(i["base_date"] == today for i in items)


def test_import_third_row_creates_empty_when_both_courses_exist(
        client, db, monkeypatch):
    _seed_broker(db)
    freeze_investment_trust_time(monkeypatch)
    _create(client, distribution_course="受取",
            monthly_distribution_yen=100)
    _create(client, distribution_course="再投資",
            monthly_distribution_yen=200)
    # 受取・再投資とも既存でも、3行目は空の新規行として
    # 登録する（#657。未設定は重複として弾かない）
    r = _import(client, _csv(_row(10000), _row(20000), _row(30000)))
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["imported"] == 3, result
    assert result["failed"] == 0, result
    items = _by_course(client)
    assert items["受取"]["units"] == 10000
    assert items["再投資"]["units"] == 20000
    assert items["受取"]["monthly_distribution_yen"] == 100
    assert items["再投資"]["monthly_distribution_yen"] == 200
    assert items[None]["units"] == 30000
    assert items[None]["monthly_distribution_yen"] is None


def test_import_third_row_creates_third_empty_row(
        client, db, monkeypatch):
    _seed_broker(db)
    freeze_investment_trust_time(monkeypatch)
    # 既存が無くても3行とも空のまま複数行として登録できる
    # （#657。未設定同士を重複として弾かない）
    r = _import(client, _csv(_row(10000), _row(20000), _row(30000)))
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["imported"] == 3, result
    assert result["failed"] == 0, result
    items = _items(client)
    assert len(items) == 3
    assert {i["units"] for i in items} == {10000, 20000, 30000}
    assert all(i["distribution_course"] is None for i in items)
    assert all(i["monthly_distribution_yen"] is None for i in items)


def test_import_failed_row_does_not_consume_existing_row(
        client, db, monkeypatch):
    _seed_broker(db)
    freeze_investment_trust_time(monkeypatch)
    _create(client, distribution_course="受取",
            monthly_distribution_yen=100)
    _create(client, distribution_course="再投資",
            monthly_distribution_yen=200)
    # 1行目は数値エラーで失敗。既存行を消費しないので、続く2行が
    # 受取・再投資の両方へ対応付く
    r = _import(client, _csv(
        f"{FUND},特定,abc,21000,17000", _row(10000), _row(20000)))
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["imported"] == 2, result
    assert result["failed"] == 1, result
    assert result["failures"][0]["row"] == 2
    items = _by_course(client)
    assert items["受取"]["units"] == 10000
    assert items["再投資"]["units"] == 20000


# ------------------------------------------------------ 画面仕様の追随

def test_screen_spec_follows_removed_import_inputs():
    spec = (REPO_ROOT / "docs" / "screens"
            / "stock-list.md").read_text(encoding="utf-8")
    # 旧仕様の記述が残らない
    assert "日付→\n  データ更新日" not in spec
    assert "分配金の取扱い→分配金の取扱い" not in spec
    assert "データ更新日の列が" not in spec
    assert "追加フォームのデータ更新日の初期値は今日" not in spec
    assert "同じファンド×証券会社×口座区分×分配金の取扱いが" \
        not in spec
    # 新仕様：突き合わせは取扱いを使わず、取扱い・分配金は
    # 上書きしない。データ更新日は投入日。
    assert "分配金の取扱い・分配金は上書きしない" in spec
    assert "データ更新日は投入日" in spec


def test_design_terms_describe_base_date_as_input_date():
    design = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
    bullet = re.search(
        r"- 「投資信託」は.*?(?=\n- 「)", design, re.S)
    assert bullet, "DESIGN.md に投資信託の用語定義が見つからない"
    terms = bullet.group(0)
    assert "「データ更新日」" in terms
    assert "投入" in terms
