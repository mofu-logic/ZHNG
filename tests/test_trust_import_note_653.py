"""Issue #653: 投資信託CSV取り込みダイアログの説明文を短くする。

仕様:
- 説明文は「どういうときに使うか」「実行すると何が起こるか」が
  分かる短い文にする。
- 「マネックスのCSV（Shift_JIS）なら…」以降は画面に出さない。
  マネックスへの対応付け自体は仕様として画面仕様に残す。
- 説明文については振る舞いの変更はしない（文言のみ）。

補足（ろじさん指摘）:
- 口座区分に「NISA 成長枠」「NISA つみたて枠」を入れられる。
  CSV取り込み・個別入力のどちらでも受け付け、株側も同じ
  許可リスト（ACCOUNT_TYPES）で統一する。既存の「NISA」は
  従来の保有のために残す。

補足2（ろじさん指摘）:
- 投資信託の「取得額」列は「平均取得額」（1万口あたり）に
  変える。CSVの平均取得単価を直接入れる。損益は評価額
  −（保有口数×平均取得額÷10,000）。既存データは
  migrationで平均取得額へ変換する（保有口数0は0）。

補足3（ろじさん指摘）:
- 分配金の取扱い（受取／再投資）をキーに含め、同じファンド
  ×証券会社×口座区分でも取扱いが違えば別レコードにする。
  表にも列を出し、CSVの「分配金の取扱い」列と個別入力の
  両方に対応する。既存行は「受取」として移行する。

補足5（ろじさん指摘）:
- 表の「基準日」は「データ更新日」に改名し、操作列の直前
  （表の最後）に置く。個別入力・CSV取り込みの項目名も
  「データ更新日」に統一する（内部名 base_date は不変）。

補足6（ろじさん指摘）:
- 投資信託の損益額とカードの損益合計額に、株の損益額と同じ
  pos / neg クラス（DESIGN.md の positive / negative
  トークン）で文字色を付ける。

レビュー要対応（PR #654）:
- DESIGN.md 第12節「用語」の投資信託の定義を「データ更新日」に
  改め、「平均取得額（1万口あたり）」「分配金の取扱い
  （受取／再投資）」も定義する。
- インポート説明文の上書き条件に分配金の取扱いを含め、取扱いが
  違えば別レコードになることが分かる文言にする。

Issue #655（2026-12-23）で補足3・補足5の一部が変わった:
CSVの列対応付けから分配金の取扱い・分配金・データ更新日を外し、
突き合わせはファンド名×証券会社×口座区分、既存行の取扱い・
分配金は上書きしない。データ更新日は入力せず投入日を自動設定
する（表の表示列は残る）。詳細は
tests/test_trust_import_inputs_655.py が正。

Issue #657 で分配金の取扱い・分配金は初期値（受取・0円）で
埋めず空（null）で登録するよう変わった。省略時は空、CSVの
同じキー行は空のまま複数行、選択肢の先頭は空。詳細は
tests/test_trust_empty_distribution_657.py が正。

Issue #657 補足で口座区分も、列が無い・空の場合は未設定に
なった。固定の許可リストに一致しない表記は Issue #659 で
「未設定で取り込む」から「証券会社の記載のまま保持する」へ
変わり、投資信託の追加・編集も選択式ではなく文字列入力に
なった。詳細は tests/test_trust_account_raw_659.py が正。
株側の口座区分は従来どおり許可リスト（ACCOUNT_TYPES）。
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _import_note():
    html = (REPO_ROOT / "web" / "app" / "templates"
            / "_investment_trusts_section.html").read_text(
                encoding="utf-8")
    dialog = re.search(
        r"id=\"trust-import-dialog\".*?</dialog>", html, re.S)
    assert dialog, "投資信託のインポートダイアログが見つからない"
    note = re.search(
        r"<div class=\"note\">(.*?)</div>", dialog.group(0), re.S)
    assert note, "インポートダイアログの説明文が見つからない"
    return note.group(1).strip()


def test_import_note_is_short_and_explains_use_and_result():
    note = _import_note()
    # どういうときに使うか
    assert "まとめて登録・更新するとき" in note
    # 列の指定方法
    assert "列番号（左から1）かヘッダ名" in note
    # 実行すると何が起こるか
    assert "上書き更新" in note
    assert "列を指定しなかった項目は既存の値を保ちます" in note
    # 短い文であること（従来は約450字）
    assert len(note) <= 160, f"説明文が長すぎる: {len(note)}字"


def test_import_note_has_no_monex_mapping():
    note = _import_note()
    assert "マネックス" not in note
    assert "Shift_JIS" not in note
    assert "分配金はCSVに無い" not in note


def test_screen_spec_keeps_monex_mapping_off_screen():
    spec = (REPO_ROOT / "docs" / "screens"
            / "stock-list.md").read_text(encoding="utf-8")
    # 対応付けの事実自体は仕様として残る
    assert "マネックスのCSV（Shift_JIS）への対応付け" in spec
    # ただし画面の説明文には出さないことが明記されている
    assert "対応付けの詳細は画面に出さない" in spec


# ------------------------------------------------- 口座区分（補足）

BROKER = "テスト証券"
ACCOUNT_TYPES_653 = (
    "特定", "NISA", "NISA 成長枠", "NISA つみたて枠", "普通")


def _seed_broker(db):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (BROKER,))
    db.commit()


def _trust_payload(**overrides):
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


def test_account_types_include_nisa_frames():
    from app.config import ACCOUNT_TYPES

    assert ACCOUNT_TYPES == ACCOUNT_TYPES_653


def test_trust_create_accepts_nisa_frames_as_separate_rows(client, db):
    _seed_broker(db)
    for account_type in ("NISA 成長枠", "NISA つみたて枠"):
        r = client.post(
            "/api/v1/investment-trusts",
            json=_trust_payload(account_type=account_type))
        assert r.status_code == 201, r.text
        assert r.json()["account_type"] == account_type
    items = client.get("/api/v1/investment-trusts").json()["items"]
    assert {i["account_type"] for i in items} == {
        "NISA 成長枠", "NISA つみたて枠"}


def test_trust_csv_import_accepts_nisa_frames(client, db):
    _seed_broker(db)
    text = (
        "ファンド名,口座区分,保有数,基準価額,平均取得額\n"
        "成長ファンド,NISA 成長枠,10000,20000,16200\n"
        "つみたてファンド,NISA つみたて枠,10000,20000,16200\n"
        "特定ファンド,特定,10000,20000,16200\n")
    r = client.post(
        "/api/v1/investment-trusts/import",
        data={
            "broker": BROKER, "has_header": "true",
            "fund_name_col": "ファンド名",
            "account_type_col": "口座区分",
            "units_col": "保有数", "base_price_col": "基準価額",
            "avg_acquisition_amount_col": "平均取得額",
        },
        files={"file": ("trusts.csv", text.encode("utf-8"),
                        "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 3, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = {i["fund_name"]: i["account_type"] for i in
             client.get("/api/v1/investment-trusts").json()["items"]}
    assert items == {
        "成長ファンド": "NISA 成長枠",
        "つみたてファンド": "NISA つみたて枠",
        "特定ファンド": "特定",
    }


def test_stock_holding_accepts_nisa_frames(client, db):
    # 株側も同じ許可リストで統一する
    _seed_broker(db)
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, %s, %s)", ("9999", "テスト銘柄", "東証"))
    db.commit()
    for account_type in ("NISA 成長枠", "NISA つみたて枠"):
        r = client.post("/api/v1/holdings", json={
            "code": "9999", "broker": BROKER,
            "account_type": account_type,
            "avg_price": 800, "shares": 100})
        assert r.status_code == 201, r.text
        assert r.json()["account_type"] == account_type


def test_account_options_include_nisa_frames(client, db):
    _seed_broker(db)
    page = client.get("/").text
    # 投資信託の追加ダイアログは口座区分を選択式にせず、
    # 証券会社の記載を文字列で入力する（#659。初期表示は空）
    dialog = re.search(
        r"id=\"trust-edit-dialog\".*?</dialog>", page, re.S)
    assert dialog, "投資信託の追加ダイアログが見つからない"
    assert '<select name="account_type">' not in dialog.group(0)
    field = re.search(
        r'<input[^>]*name="account_type"[^>]*>', dialog.group(0))
    assert field, "口座区分の入力欄が見つからない"
    assert not re.search(r'value="[^"]+"', field.group(0))
    # ラベルは「口座区分」、既知の値は datalist で候補提示
    # （詳細は test_trust_account_raw_659.py が正）
    assert re.search(r"<label>口座区分\s*<input", dialog.group(0))
    assert 'maxlength="100"' in field.group(0)
    datalist = re.search(r"<datalist[^>]*>(.*?)</datalist>",
                         dialog.group(0), re.S)
    assert datalist, "候補提示の datalist が見つからない"
    assert re.findall(r'<option value="([^"]*)"',
                      datalist.group(1)) == list(ACCOUNT_TYPES_653)
    # 株側の絞り込み・選択肢は従来どおり許可リストの並び
    assert "NISA 成長枠" in page
    assert "NISA つみたて枠" in page


# --------------------------------------- 平均取得額（補足2）

def _avg_payload(**overrides):
    payload = _trust_payload()
    payload.update(overrides)
    return payload


def test_trust_profit_uses_avg_acquisition_amount(client, db):
    _seed_broker(db)
    r = client.post("/api/v1/investment-trusts", json=_avg_payload())
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["avg_acquisition_amount_yen"] == 16200
    assert "acquisition_amount_yen" not in item
    # 評価額 123456*20000/10000=246912
    # 損益 = 246912 - round(123456*16200/10000=199998.72) = 46913
    assert item["evaluation_amount_yen"] == 246912
    assert item["profit_yen"] == 46913


def test_trust_csv_import_takes_avg_price_directly(client, db):
    _seed_broker(db)
    text = (
        "銘柄名,口座区分,保有数,基準価額,平均取得単価\n"
        "成長ファンド,NISA 成長枠,123456,20000,16200\n")
    r = client.post(
        "/api/v1/investment-trusts/import",
        data={
            "broker": BROKER, "has_header": "true",
            "fund_name_col": "銘柄名",
            "account_type_col": "口座区分",
            "units_col": "保有数", "base_price_col": "基準価額",
            "avg_acquisition_amount_col": "平均取得単価",
        },
        files={"file": ("trusts.csv", text.encode("utf-8"),
                        "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    item = client.get("/api/v1/investment-trusts").json()["items"][0]
    assert item["avg_acquisition_amount_yen"] == 16200
    assert item["profit_yen"] == 46913


def test_trust_table_column_is_avg_acquisition_amount(client, db):
    _seed_broker(db)
    page = client.get("/").text
    assert "data-sort=\"avg_acquisition_amount_yen\"" in page
    assert ">平均取得額</th>" in page
    assert "平均取得額（1万口あたり、円）" in page
    assert "平均取得額の列" in page


def test_migration_converts_acquisition_to_avg(scratch_db):
    from conftest import run_alembic, scratch_db_url

    conn = scratch_db
    url = scratch_db_url(conn.info.dbname)
    run_alembic(url, "upgrade", "0045_nisa_account_frames")
    conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, units, base_price_yen, base_date,"
        " acquisition_amount_yen, monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s),"
        " (%s, %s, %s, %s, %s, %s, %s, %s)",
        ("変換ファンド", BROKER, "特定", 123456, 20000,
         "2026-12-20", 200000, 1000,
         "口数ゼロファンド", BROKER, "特定", 0, 20000,
         "2026-12-20", 5000, 0))
    conn.commit()
    run_alembic(url, "upgrade", "head")
    cols = {r[0] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_name = %s", ("investment_trusts",)).fetchall()}
    assert "avg_acquisition_amount_yen" in cols
    assert "acquisition_amount_yen" not in cols
    rows = {r[0]: float(r[1]) for r in conn.execute(
        "SELECT fund_name, avg_acquisition_amount_yen"
        " FROM investment_trusts").fetchall()}
    # 平均取得額 = 取得額 * 10000 / 保有口数
    assert abs(rows["変換ファンド"]
               - 200000 * 10000 / 123456) < 0.01
    assert rows["口数ゼロファンド"] == 0


# --------------------------------- 分配金の取扱い（補足3）

def test_trust_distribution_course_is_part_of_key(client, db):
    _seed_broker(db)
    for course in ("受取", "再投資"):
        r = client.post(
            "/api/v1/investment-trusts",
            json=_avg_payload(account_type="特定",
                              distribution_course=course))
        assert r.status_code == 201, r.text
        assert r.json()["distribution_course"] == course
    # 同じ口座区分・取扱いでは重複として弾く
    # （口座区分未設定なら弾かない。#657）
    r = client.post(
        "/api/v1/investment-trusts",
        json=_avg_payload(account_type="特定",
                          distribution_course="受取"))
    assert r.status_code == 409, r.text
    # 省略時は空（#657。初期値で埋めない）
    r = client.post(
        "/api/v1/investment-trusts",
        json=_avg_payload(fund_name="省略ファンド"))
    assert r.status_code == 201, r.text
    assert r.json()["distribution_course"] is None
    # 許可リスト外は422
    r = client.post(
        "/api/v1/investment-trusts",
        json=_avg_payload(fund_name="不正ファンド",
                          distribution_course="現金"))
    assert r.status_code == 422, r.text


def test_trust_csv_import_same_key_rows_stay_empty(client, db):
    # #655・#657: 取扱いの列は取り込まない。同じファンド×
    # 証券会社×口座区分の行が2つあれば、空のまま複数行として
    # 登録する（CSV内の取扱い列は読まず、受取／再投資も
    # 割り当てない）。
    _seed_broker(db)
    text = (
        "銘柄名,口座区分,分配金の取扱い,保有数,基準価額,"
        "平均取得単価\n"
        "同じファンド,NISA 成長枠,再投資,10000,20000,16200\n"
        "同じファンド,NISA 成長枠,受取,20000,20000,16200\n")
    r = client.post(
        "/api/v1/investment-trusts/import",
        data={
            "broker": BROKER, "has_header": "true",
            "fund_name_col": "銘柄名",
            "account_type_col": "口座区分",
            "units_col": "保有数", "base_price_col": "基準価額",
            "avg_acquisition_amount_col": "平均取得単価",
        },
        files={"file": ("trusts.csv", text.encode("utf-8"),
                        "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = client.get("/api/v1/investment-trusts").json()["items"]
    assert {i["units"] for i in items} == {10000, 20000}
    assert all(i["distribution_course"] is None for i in items)
    assert all(i["monthly_distribution_yen"] is None for i in items)


def test_trust_table_and_forms_show_distribution_course(client, db):
    _seed_broker(db)
    page = client.get("/").text
    assert "data-sort=\"distribution_course\"" in page
    assert ">分配金の取扱い</th>" in page
    # CSVの列対応付けからは外す（#655）。表と個別入力には残る
    assert "分配金の取扱いの列" not in page
    dialog = re.search(
        r"id=\"trust-edit-dialog\".*?</dialog>", page, re.S)
    assert dialog
    select = re.search(
        r"<select name=\"distribution_course\">(.*?)</select>",
        dialog.group(0), re.S)
    assert select, "分配金の取扱いの選択肢が見つからない"
    values = re.findall(r"<option value=\"([^\"]*)\"", select.group(1))
    # 先頭は空（初期表示は空。#657）
    assert values == ["", "受取", "再投資"]


def test_migration_adds_distribution_course(scratch_db):
    from conftest import run_alembic, scratch_db_url

    conn = scratch_db
    url = scratch_db_url(conn.info.dbname)
    run_alembic(url, "upgrade", "0046_trust_avg_acquisition")
    conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, units, base_price_yen, base_date,"
        " avg_acquisition_amount_yen, monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        ("既存ファンド", BROKER, "特定", 10000, 20000,
         "2026-12-20", 16200, 0))
    conn.commit()
    run_alembic(url, "upgrade", "head")
    row = conn.execute(
        "SELECT distribution_course FROM investment_trusts"
    ).fetchone()
    # 既存行は受取として移行する
    assert row[0] == "受取"
    # 同じキーでも取扱いが違えば別行で持てる
    conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ("既存ファンド", BROKER, "特定", "再投資", 10000, 20000,
         "2026-12-20", 16200, 0))
    conn.commit()


# --------------------------------------- データ更新日（補足5）

def test_trust_table_data_updated_date_column_last(client, db):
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
    assert ">基準日<" not in page
    # 表の表示列は残るが、個別入力・CSV取り込みの入力項目は
    # 外す（#655。投入日を自動設定する）
    assert "データ更新日 <input" not in page
    assert "データ更新日の列" not in page
    assert "分配金の列" not in page


# --------------------------------------- 損益の色付け（補足6）

def test_trust_profit_and_kpi_are_colored(client, db):
    _seed_broker(db)
    # 含み益のファンドと含み損のファンド
    r = client.post("/api/v1/investment-trusts", json=_avg_payload())
    assert r.status_code == 201, r.text
    r = client.post(
        "/api/v1/investment-trusts",
        json=_avg_payload(fund_name="含み損ファンド",
                          avg_acquisition_amount_yen=30000))
    assert r.status_code == 201, r.text
    page = client.get("/").text
    # 株の損益と同じ pos / neg クラスで色付けする
    assert "class=\"num pos\">+46,913</td>" in page
    assert "class=\"num neg\">-" in page
    # カードの損益合計額にも同じ色付けをする（サマリー最上段 #1021）。
    summary = client.get("/summary").text
    assert re.search(r"損益合計額.*?class=\"v (pos|neg)\"", summary, re.S)


# --------------------------------------- レビュー要対応（PR #654）

def test_import_note_explains_matching_without_distribution_course():
    note = _import_note()
    # #655: 突き合わせはファンド×証券会社×口座で、取扱いは
    # 使わない。既存行の取扱い・分配金は上書きしないことが
    # 分かる文言にする
    assert "同じ証券会社・口座・分配金の取扱い" not in note
    assert "取扱いが違えば別レコード" not in note
    assert "分配金の取扱い" in note
    assert "分配金" in note
    assert "保ち" in note or "変えません" in note


def test_design_terms_follow_trust_terms():
    design = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
    bullet = re.search(
        r"- 「投資信託」は.*?(?=\n- 「)", design, re.S)
    assert bullet, "DESIGN.md に投資信託の用語定義が見つからない"
    terms = bullet.group(0)
    # 画面の改名に追随し、旧称「基準日」は定義に残さない
    assert "「基準日」" not in terms
    assert "「データ更新日」" in terms
    # 新用語も定義する
    assert "「平均取得額（1万口あたり）」" in terms
    assert "「分配金の取扱い（受取／再投資）」" in terms
