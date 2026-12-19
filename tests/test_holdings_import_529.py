"""保有銘柄インポートの列指定の説明と失敗の記録（Issue #529）。

- 列指定の説明文は、列番号が「左から数えた列の位置（1から）」、
  ヘッダ名が「CSV先頭行の見出しをそのまま書く」ことを例つき
  （例：3、または「銘柄コード」）で明記する。
- 先頭行がヘッダ行かどうかは明示チェック（has_header）で指定する。
  列番号だけで指定しても、チェックがあれば先頭行をデータとして
  失敗させず読み飛ばす。読み飛ばしたことは結果
  （header_skipped）と結果表示で分かる形にする。ヘッダ名で
  指定した場合は従来どおり先頭行をヘッダ行として扱う。
  has_header を送らない API 呼び出しは従来の判定のまま。
- 取り込み失敗の行と理由は holding.imported イベントの failures
  属性（JSON文字列）に残し、ダイアログを閉じた後もログ画面で
  確認できる。失敗がある場合は WARNING とする。理由文に CSV の
  実データ（保有実額など）は含めない。
"""
import json

from conftest import seed_stock_holding
from test_holdings_import import (
    FULL_MAPPING,
    NUMBER_MAPPING,
    _csv,
    _import,
    _seed_broker,
    _seed_stock,
)


def _import_modal(page):
    start = page.index('id="holding-import-dialog"')
    end = page.index("</script>", start)
    return page[start:end]


def _imported_logs(db):
    return db.execute(
        "SELECT * FROM app_logs WHERE body = 'holding.imported'"
        " ORDER BY id"
    ).fetchall()


def test_import_modal_column_help_and_header_checkbox(client, db):
    seed_stock_holding(db)
    _seed_broker(db)
    page = client.get("/").text
    modal = _import_modal(page)
    # 列番号・ヘッダ名の意味と両形式の例が明記されている。
    assert "左から数えた列の位置（1から）" in modal
    assert "CSV先頭行の見出しをそのまま" in modal
    assert "例：3、または「銘柄コード」" in modal
    # 旧説明文は残っていない。
    assert "ヘッダ名（例：コード）または列番号（1から）" not in modal
    # 先頭行がヘッダ行かどうかの明示チェックがあり、証券会社CSVの
    # 通常形（見出し付き）に合わせて既定でチェックが入っている。
    assert 'name="has_header"' in modal
    assert "先頭行はヘッダ行（見出し）" in modal
    assert "オンの場合、先頭行は取り込まず2行目から取り込みます" in modal
    # 配置はCSVファイル入力の次（列指定の入力より前）。
    assert modal.index('name="file"') < modal.index('name="has_header"')
    assert modal.index('name="has_header"') < modal.index('name="code_col"')
    checkbox = modal[modal.index('name="has_header"'):]
    assert "checked" in checkbox[:checkbox.index(">")]
    # 読み飛ばした場合は結果表示でその旨が分かる。
    assert "s.header_skipped" in page
    assert "先頭行をヘッダ行として読み飛ばしました" in page


def test_import_number_mapping_with_header_check_skips_first_row(
        client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,10,2,保護"])
    r = _import(client, data, NUMBER_MAPPING, has_header="true")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 1
    assert body["failed"] == 0
    assert body["failures"] == []
    assert body["header_skipped"] is True
    rows = _imported_logs(db)
    assert len(rows) == 1
    assert rows[0]["severity"] == "INFO"
    attrs = rows[0]["attributes"]
    assert attrs["header_skipped"] is True
    assert json.loads(attrs["failures"]) == []


def test_import_number_mapping_without_header_check_keeps_old_behavior(
        client, db):
    # has_header を送らない既存の API 呼び出しは従来どおり:
    # 列番号だけの指定では先頭行もデータ行として扱う。
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,10,2,保護"])
    r = _import(client, data, NUMBER_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["header_skipped"] is False
    assert body["baselines"] == 1
    assert [f["row"] for f in body["failures"]] == [1]


def test_import_header_name_mapping_skips_header_without_check(
        client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,10,2,保護"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 1
    assert body["failed"] == 0
    assert body["header_skipped"] is True


def test_import_failures_are_logged_without_csv_values(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv([
        "9999,特定,800,100,10,2,保護",
        # 株数が数値でない行。平均取得単価の実額が理由に漏れないこと。
        "9999,特定,123456,abc,0,0,",
        # 口座が不正な行。口座列のセル値（列指定を誤ると実額等が
        # 入りうる）が理由に漏れないこと。
        "9999,987654321,800,100,0,0,",
    ])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 1
    assert body["failed"] == 2
    assert [f["row"] for f in body["failures"]] == [3, 4]
    reasons = " ".join(f["reason"] for f in body["failures"])
    assert "123456" not in reasons
    assert "987654321" not in reasons
    # ダイアログを閉じた後もログで失敗行と理由を確認できる。
    rows = _imported_logs(db)
    assert len(rows) == 1
    assert rows[0]["severity"] == "WARNING"
    attrs = rows[0]["attributes"]
    assert attrs["baselines"] == 1
    assert attrs["failed"] == 2
    assert json.loads(attrs["failures"]) == body["failures"]
    assert "123456" not in str(attrs)
    assert "987654321" not in str(attrs)
