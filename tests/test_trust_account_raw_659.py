"""Issue #659: 投資信託の口座区分は証券会社の記載のまま保持する。

仕様（ろじさん決定 2026-12-23）:
- 投資信託の口座区分は証券会社の独自の記載なので、そのままの
  文字列で保持する。固定の許可リスト（ACCOUNT_TYPES）に一致
  しない値を未設定に寄せたり弾いたりしない（#657補足の
  「一致しなければ未設定」はこの仕様で置き換わる）。
- CSVインポートではCSVの口座区分の文字列をそのまま入れる。
  再インポートの突き合わせ（ファンド名×証券会社×口座区分）も
  その文字列で行う。未知表記でも2回目は同じ行を更新し、
  新規行が増えない。表記が違えば別の行になる。
- 追加・編集（個別入力・API含む）でも口座区分を文字列として
  入力・保持できる。追加だけ選択式のまま・初期値が入る等の
  不整合を残さない。空（省略・null・空文字・空白だけ）は
  未設定（null）として扱う。
- 株側の口座区分の振る舞いは変えない。株は従来どおり固定の
  許可リストで、許可リスト外は弾く。切り離すのは投資信託側
  だけである。
- 前後の空白は現行の作法（CSV・ファンド名等の strip）に沿って
  取り除く。正規化はそれだけとし、全角／半角・内部空白の
  違いは別表記として扱う（突き合わせでも同一視しない）。
- 最大文字数は100字。101字は追加・編集APIでは弾き、CSVでは
  失敗行にし、DB制約でも保持できない。フォームも上限を
  maxlength=100 で示す。
- 追加・編集フォーム（共通ダイアログ）では既知の値
  （ACCOUNT_TYPES の5値）を候補提示する。候補提示の既存
  パターンはリポジトリに無いため、標準の datalist を使う：
  自由入力の input に list 属性で datalist を結び、候補は
  ACCOUNT_TYPES の並びどおり。候補外の自由入力も可。
- フォームのラベルは「口座区分」に統一する（追加・編集
  ダイアログの「口座」、インポートダイアログの「口座の列」
  を改める。株側の「口座」表記は触らない）。
- 既存の未設定（NULL）行は移行で埋めず、手で直す前提で
  そのまま残す。
- migration の downgrade では口座区分の CHECK 制約
  （許可リスト）を戻さない。証券会社の表記を持つ行が
  あっても downgrade でき、戻した後もその表記を保持できる。
"""

import io
import re

import psycopg
import pytest

from conftest import run_alembic, scratch_db_url

BROKER = "テスト証券"
FUND = "テスト全世界株式ファンド"
# 固定の許可リストに無い、証券会社固有表記の例（架空の表記）
RAW = "成長投資枠"
RAW2 = "つみたて投資枠"
PREVIOUS_HEAD = "0048_trust_empty_fields"
# 既知の値（候補提示する値。株側の許可リストと同じ並び）
KNOWN = ("特定", "NISA", "NISA 成長枠", "NISA つみたて枠", "普通")


def _seed_broker(db):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (BROKER,))
    db.commit()


def _payload(**overrides):
    payload = {
        "fund_name": FUND,
        "broker": BROKER,
        "units": 10000,
        "base_price_yen": 20000,
        "avg_acquisition_amount_yen": 16200,
    }
    payload.update(overrides)
    return payload


def _create(client, **overrides):
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(**overrides))
    assert r.status_code == 201, r.text
    return r.json()


def _put(client, item_id, **overrides):
    return client.put(f"/api/v1/investment-trusts/{item_id}",
                      json=_payload(**overrides))


def _items(client):
    r = client.get("/api/v1/investment-trusts")
    assert r.status_code == 200, r.text
    return r.json()["items"]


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
        "/api/v1/investment-trusts/import",
        data=data,
        files={"file": ("trusts.csv",
                        io.BytesIO(csv_text.encode()),
                        "text/csv")})


def _csv(*rows):
    header = "ファンド名,口座区分,保有口数,基準価額,平均取得額"
    return "\n".join([header, *rows]) + "\n"


def _row(units, account_type=RAW, fund=FUND):
    return f"{fund},{account_type},{units},21000,17000"


# ------------------------------------------------------ 追加API

def test_create_keeps_raw_account_type(client, db):
    _seed_broker(db)
    item = _create(client, account_type=RAW)
    assert item["account_type"] == RAW
    # 一覧・DBでもそのままの文字列で保持する（未設定に寄せない）
    assert _items(client)[0]["account_type"] == RAW
    row = db.execute(
        "SELECT account_type FROM investment_trusts WHERE id = %s",
        (item["id"],)).fetchone()
    assert row["account_type"] == RAW
    # 表にもそのまま表示する
    assert RAW in client.get("/").text


def test_create_raw_account_types_are_separate_rows(client, db):
    _seed_broker(db)
    _create(client, account_type=RAW, distribution_course="受取")
    # 表記が違えば別の行で持てる
    _create(client, account_type=RAW2, distribution_course="受取")
    # 許可リストの値も従来どおりそのまま持てる
    _create(client, account_type="NISA 成長枠",
            distribution_course="受取")
    assert {i["account_type"] for i in _items(client)} == {
        RAW, RAW2, "NISA 成長枠"}
    # 同じ表記・同じ取扱いの重複は従来どおり弾く
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(account_type=RAW,
                                  distribution_course="受取"))
    assert r.status_code == 409, r.text


def test_create_empty_account_type_is_unset(client, db):
    _seed_broker(db)
    # 省略・null・空文字・空白だけは未設定（初期値で埋めない）
    payload = _payload()
    r = client.post("/api/v1/investment-trusts", json=payload)
    assert r.status_code == 201, r.text
    assert r.json()["account_type"] is None
    for empty in (None, "", "   "):
        item = _create(client, account_type=empty, units=20000)
        assert item["account_type"] is None
    assert all(i["account_type"] is None for i in _items(client))


def test_create_strips_surrounding_whitespace_only(client, db):
    _seed_broker(db)
    item = _create(client, account_type=f"  {RAW}  ")
    assert item["account_type"] == RAW
    # 内部の空白・記号はそのまま保持する
    item = _create(client, fund_name="別ファンド",
                   account_type="NISA 成長投資枠（テスト）")
    assert item["account_type"] == "NISA 成長投資枠（テスト）"


# ------------------------------------------------------ 編集API

def test_edit_sets_changes_and_clears_raw_account_type(client, db):
    _seed_broker(db)
    item = _create(client, account_type=None)
    # 編集で証券会社の表記をそのまま入力できる
    r = _put(client, item["id"], account_type=RAW)
    assert r.status_code == 200, r.text
    assert r.json()["account_type"] == RAW
    # 他の項目だけ直しても表記が固定値・未設定へ変わらない
    r = _put(client, item["id"], account_type=RAW, units=20000)
    assert r.status_code == 200, r.text
    assert r.json()["units"] == 20000
    assert r.json()["account_type"] == RAW
    # 別の表記へ変更できる
    r = _put(client, item["id"], account_type=RAW2, units=20000)
    assert r.status_code == 200, r.text
    assert r.json()["account_type"] == RAW2
    # 空（null・空文字）へ戻すと未設定になる
    for empty in (None, ""):
        r = _put(client, item["id"], account_type=empty,
                 units=20000)
        assert r.status_code == 200, r.text
        assert r.json()["account_type"] is None


# ------------------------------------------------------ 追加・編集フォーム

def test_add_edit_form_account_type_is_free_text_empty(client, db):
    _seed_broker(db)
    page = client.get("/").text
    dialog = re.search(
        r'id="trust-edit-dialog".*?</dialog>', page, re.S)
    assert dialog, "投資信託の追加ダイアログが見つからない"
    body = dialog.group(0)
    # 追加・編集とも選択式ではなく文字列を入力できる欄にする
    # （候補提示の datalist 併用は妨げない）
    assert '<select name="account_type">' not in body
    field = re.search(
        r'<input[^>]*name="account_type"[^>]*>', body)
    assert field, "口座区分の入力欄が見つからない"
    tag = field.group(0)
    assert 'type="text"' in tag or "type=" not in tag
    # ラベルは「口座区分」に統一する（現行「口座」から変更）
    assert re.search(r"<label>口座区分\s*<input[^>]*"
                     r'name="account_type"', body), \
        "口座区分のラベルが無い"
    assert not re.search(r"<label>口座\s", body)
    # 最大100字をフォームでも示す
    assert 'maxlength="100"' in tag
    # 既知の値を datalist で候補提示し、自由入力も妨げない
    list_id = re.search(r'list="([^"]+)"', tag)
    assert list_id, "候補提示（datalist）への結び付けが無い"
    datalist = re.search(
        r'<datalist id="' + re.escape(list_id.group(1))
        + r'">(.*?)</datalist>', body, re.S)
    assert datalist, "候補提示の datalist が見つからない"
    candidates = re.findall(
        r'<option value="([^"]*)"', datalist.group(1))
    assert candidates == list(KNOWN)
    # 初期表示は空で、必須にしない（空は未設定）
    assert "required" not in tag
    assert not re.search(r'value="[^"]+"', tag)
    assert "account_type: '特定'" not in page
    # 空のまま保存したら空文字ではなくnullを送る
    assert re.search(
        r"account_type:\s*(?:strOrNull\(|"
        r"[^,]*?(?:\?\s*null|\|\|\s*null))", page, re.S), \
        "口座区分の空がnullとして送られない"
    # 既存行を編集で開いたとき、保持している表記が欄に入る
    # （未設定は空欄。nullをそのまま欄へ入れない）
    assert re.search(
        r"account_type[^\n;]*(?:\?\?|\|\|)\s*''",
        page), "編集時に口座区分が欄へ入らない"
    # インポートダイアログのラベルも「口座区分」に統一する
    import_dialog = re.search(
        r'id="trust-import-dialog".*?</dialog>', page, re.S)
    assert import_dialog, "投資信託のインポートダイアログが無い"
    assert "口座区分の列" in import_dialog.group(0)
    assert "口座の列" not in import_dialog.group(0)


# ------------------------------------------------------ 最大文字数・正規化

def test_account_type_max_length_100_create_and_edit(client, db):
    _seed_broker(db)
    # 100字ちょうどは保持できる
    hundred = "あ" * 100
    item = _create(client, account_type=hundred)
    assert item["account_type"] == hundred
    # 101字は追加APIで弾く（切り詰めて保持しない）
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(fund_name="別ファンド",
                                  account_type="あ" * 101))
    assert r.status_code == 422, r.text
    # 編集APIでも101字は弾き、既存の値は変わらない
    r = _put(client, item["id"], account_type="あ" * 101)
    assert r.status_code == 422, r.text
    assert _items(client)[0]["account_type"] == hundred
    # 前後空白を除いて100字なら受け付ける（上限は除去後の長さ）
    item = _create(client, fund_name="空白ファンド",
                   account_type="  " + "い" * 100 + "  ")
    assert item["account_type"] == "い" * 100


def test_no_normalization_beyond_trim(client, db):
    _seed_broker(db)
    # 全角／半角・内部空白の違いは別表記で、別の行になる
    variants = ["NISA 成長枠", "NISA\u3000成長枠", "NISA成長枠",
                "\uff4e\uff49\uff53\uff41 成長枠"]
    for v in variants:
        _create(client, account_type=v, distribution_course="受取")
    assert {i["account_type"] for i in _items(client)} == set(variants)
    # 前後の空白（全角空白含む）だけ取り除く
    item = _create(client, fund_name="別ファンド",
                   account_type=f"\u3000{RAW}\u3000")
    assert item["account_type"] == RAW
    # CSVの突き合わせでも内部空白の違いを同一視しない：
    # 全角空白のCSV行は全角空白の既存行にだけ対応付け、
    # 半角空白の既存行は更新しない（新規行も増えない）
    r = _import(client, _csv(_row(30000,
                                  account_type="NISA\u3000成長枠")))
    assert r.json()["imported"] == 1, r.json()
    rows = [i for i in _items(client) if i["fund_name"] == FUND]
    assert len(rows) == len(variants)
    by_type = {}
    for i in rows:
        by_type.setdefault(i["account_type"], []).append(i["units"])
    assert by_type["NISA 成長枠"] == [10000]
    assert by_type["NISA\u3000成長枠"] == [30000]


# ------------------------------------------------------ CSVインポート

def test_csv_import_keeps_raw_account_type(client, db):
    _seed_broker(db)
    r = _import(client, _csv(
        _row(10000, account_type=RAW, fund="未知ファンド"),
        _row(20000, account_type=RAW2, fund="未知ファンド"),
        _row(10000, account_type="NISA 成長枠", fund="一致ファンド"),
        _row(10000, account_type="", fund="空セルファンド"),
    ))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 4, r.json()
    assert r.json()["failed"] == 0, r.json()
    by_fund = {}
    for i in _items(client):
        by_fund.setdefault(i["fund_name"], []).append(i)
    # 未知表記は未設定に寄せず、そのままの文字列で入る。
    # 表記が違えば同じファンドでも別の行になる
    unknown = by_fund["未知ファンド"]
    assert {i["account_type"] for i in unknown} == {RAW, RAW2}
    assert by_fund["一致ファンド"][0]["account_type"] == "NISA 成長枠"
    # 空のセルは未設定（初期値で埋めない）
    assert by_fund["空セルファンド"][0]["account_type"] is None


def test_csv_reimport_matches_by_raw_account_type(client, db):
    _seed_broker(db)
    r = _import(client, _csv(_row(10000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    first = _items(client)[0]
    assert first["account_type"] == RAW
    # 取扱い・分配金を後から入れておく（再インポートで消えない）
    r = _put(client, first["id"], account_type=RAW, units=10000,
             distribution_course="受取", monthly_distribution_yen=100)
    assert r.status_code == 200, r.text
    # 同じ未知表記で再インポートすると同じ行を更新し、
    # 新規行は増えない
    r = _import(client, _csv(_row(30000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = _items(client)
    assert len(items) == 1
    assert items[0]["id"] == first["id"]
    assert items[0]["account_type"] == RAW
    assert items[0]["units"] == 30000
    assert items[0]["distribution_course"] == "受取"
    assert items[0]["monthly_distribution_yen"] == 100
    # 表記が違う行は別のキーとして新規行になる
    r = _import(client, _csv(_row(40000, account_type=RAW2)))
    assert r.json()["imported"] == 1, r.json()
    items = _items(client)
    assert len(items) == 2
    assert {i["account_type"] for i in items} == {RAW, RAW2}


def test_csv_raw_does_not_match_unset_row(client, db):
    _seed_broker(db)
    # 口座区分未設定の既存行に、未知表記のCSV行を
    # 対応付けない（突き合わせは文字列そのもの）
    unset = _create(client, account_type=None, units=10000,
                    distribution_course="受取",
                    monthly_distribution_yen=100)
    r = _import(client, _csv(_row(30000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    items = {i["id"]: i for i in _items(client)}
    assert len(items) == 2
    assert items[unset["id"]]["account_type"] is None
    assert items[unset["id"]]["units"] == 10000
    raw_items = [i for i in items.values()
                 if i["account_type"] == RAW]
    assert len(raw_items) == 1
    assert raw_items[0]["units"] == 30000


def test_csv_import_strips_surrounding_whitespace(client, db):
    _seed_broker(db)
    r = _import(client, _csv(_row(10000, account_type=f" {RAW} ")))
    assert r.json()["imported"] == 1, r.json()
    assert _items(client)[0]["account_type"] == RAW
    # 空白を除いた同じ表記で再インポートすれば同じ行を更新する
    r = _import(client, _csv(_row(20000)))
    assert r.json()["imported"] == 1, r.json()
    items = _items(client)
    assert len(items) == 1
    assert items[0]["units"] == 20000


def test_csv_account_type_max_length_100(client, db):
    _seed_broker(db)
    # 100字は取り込み、101字は失敗行にして他の行は取り込む
    r = _import(client, _csv(
        _row(10000, account_type="あ" * 100, fund="上限ファンド"),
        _row(10000, account_type="あ" * 101, fund="超過ファンド"),
    ))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    assert r.json()["failed"] == 1, r.json()
    assert "口座区分" in r.json()["failures"][0]["reason"]
    items = _items(client)
    assert len(items) == 1
    assert items[0]["account_type"] == "あ" * 100


# ------------------------------------------------------ 株側は従来どおり

def test_stock_side_still_rejects_raw_account_type(client, db):
    _seed_broker(db)
    # 同じ文字列でも、株は許可リスト外として弾き、投資信託は
    # 受け付ける（切り離すのは投資信託側だけ）
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, %s, %s)", ("9999", "テスト銘柄", "東証"))
    db.commit()
    r = client.post("/api/v1/holdings", json={
        "code": "9999", "broker": BROKER,
        "account_type": RAW, "avg_price": 800, "shares": 100})
    assert r.status_code == 422, r.text
    # 株側は許可リストの値なら従来どおり受け付ける
    r = client.post("/api/v1/holdings", json={
        "code": "9999", "broker": BROKER,
        "account_type": "NISA 成長枠",
        "avg_price": 800, "shares": 100})
    assert r.status_code == 201, r.text
    assert r.json()["account_type"] == "NISA 成長枠"
    # 投資信託側は同じ文字列をそのまま受け付ける
    item = _create(client, account_type=RAW)
    assert item["account_type"] == RAW


# ------------------------------------------------------ マイグレーション

def test_migration_allows_raw_trust_account_only(scratch_db):
    conn = scratch_db
    url = scratch_db_url(conn.info.dbname)
    run_alembic(url, "upgrade", PREVIOUS_HEAD)
    conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (FUND, BROKER, "特定", "受取", 10000, 20000,
         "2026-12-20", 16200, 777))
    # 既存の未設定（NULL）行も用意する
    conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ("未設定ファンド", BROKER, None, None, 10000, 20000,
         "2026-12-20", 16200, None))
    conn.commit()

    run_alembic(url, "upgrade", "head")

    # 既存データはそのまま残り、未設定行は移行で埋めない
    # （手で直す前提）
    rows = dict(conn.execute(
        "SELECT fund_name, account_type FROM investment_trusts"
        ).fetchall())
    assert rows == {FUND: "特定", "未設定ファンド": None}
    # 投資信託は許可リスト外の表記もDBで保持できる
    conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (FUND, BROKER, RAW, None, 10000, 20000,
         "2026-12-20", 16200, None))
    conn.commit()
    # 株側のDB制約は従来どおり許可リスト外を弾く
    conn.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, %s, %s)", ("9999", "テスト銘柄", "東証"))
    conn.commit()
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO holdings(code, account_type, avg_price,"
            " shares) VALUES (%s, %s, %s, %s)",
            ("9999", RAW, 800, 100))
    conn.rollback()
    # DBでも100字までは保持でき、101字は制約で弾く
    conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ("上限ファンド", BROKER, "あ" * 100, None, 10000, 20000,
         "2026-12-20", 16200, None))
    conn.commit()
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO investment_trusts(fund_name, broker,"
            " account_type, distribution_course, units,"
            " base_price_yen, base_date,"
            " avg_acquisition_amount_yen, monthly_distribution_yen)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ("超過ファンド", BROKER, "あ" * 101, None, 10000, 20000,
             "2026-12-20", 16200, None))
    conn.rollback()
    # downgrade では CHECK 制約（許可リスト）を戻さない：
    # 証券会社の表記・未設定の行があっても戻せて、戻した後も
    # その表記を保持・追加できる
    run_alembic(url, "downgrade", PREVIOUS_HEAD)
    rows = conn.execute(
        "SELECT account_type FROM investment_trusts"
        " WHERE fund_name = %s", (FUND,)).fetchall()
    assert {r[0] for r in rows} == {"特定", RAW}
    conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ("戻し後ファンド", BROKER, RAW2, None, 10000, 20000,
         "2026-12-20", 16200, None))
    conn.commit()
