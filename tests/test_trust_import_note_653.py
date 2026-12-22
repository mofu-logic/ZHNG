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
            / "holdings.md").read_text(encoding="utf-8")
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
        "base_date": "2026-12-20",
        "acquisition_amount_yen": 200000,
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
        "ファンド名,口座区分,保有数,基準価額,日付,取得額\n"
        "成長ファンド,NISA 成長枠,10000,20000,2026/12/20,200000\n"
        "つみたてファンド,NISA つみたて枠,10000,20000,2026/12/20,200000\n"
        "特定ファンド,特定,10000,20000,2026/12/20,200000\n")
    r = client.post(
        "/api/v1/investment-trusts/import",
        data={
            "broker": BROKER, "has_header": "true",
            "fund_name_col": "ファンド名",
            "account_type_col": "口座区分",
            "units_col": "保有数", "base_price_col": "基準価額",
            "base_date_col": "日付",
            "acquisition_amount_col": "取得額",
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
    # 投資信託の追加ダイアログの口座選択肢
    dialog = re.search(
        r"id=\"trust-edit-dialog\".*?</dialog>", page, re.S)
    assert dialog, "投資信託の追加ダイアログが見つからない"
    select = re.search(
        r"<select name=\"account_type\">(.*?)</select>",
        dialog.group(0), re.S)
    assert select, "口座の選択肢が見つからない"
    values = re.findall(r"<option value=\"([^\"]*)\"", select.group(1))
    assert values == list(ACCOUNT_TYPES_653)
    # 株側の絞り込みも同じ並び
    assert "NISA 成長枠" in page
    assert "NISA つみたて枠" in page
