"""Issue #135 分割PR 135a: 証券会社マスタの API と設定画面の証券会社セクション。

仕様（親担当から渡された 135a の分割仕様）が定める契約を、実装に
先立って失敗するテストで固定する。対象は /api/v1/brokers の
CRUD と、設定画面（GET /settings）の「証券会社」セクション:

1. GET /api/v1/brokers は登録済み証券会社を名前順で返し、各要素は
   name と参照件数（holdings / buy_lots / sales / holding_events の
   各テーブルでその証券会社を参照している行数）を含む。
2. POST /api/v1/brokers（{"name": "..."}）は 201 で作成する。
   前後の空白は取り除く。空文字（空白のみを含む）は 422 か 400 で
   拒否し、100 文字超も拒否する。既存と同名は 409。
3. PUT /api/v1/brokers/{name}（{"name": "新しい名前"}）の名称変更は
   holdings / buy_lots / sales / holding_events の broker 列にも
   伝播する。存在しない名前は 404、変更先が既存と同名は 409、
   空文字は拒否する。
4. DELETE /api/v1/brokers/{name} は未使用なら 204 で削除できる。
   いずれかのテーブルから参照されている場合は 409 で、理由
   （どの種別に何件使われているか）が detail から分かる。
   存在しない名前は 404。
5. GET /settings の HTML に「証券会社」セクションがあり、証券会社の
   追加フォーム（名前入力と「証券会社の追加」ボタン）と登録済みの
   証券会社名が表示される。使用中の証券会社には削除できない理由の
   表示がある。

参照件数の JSON での持ち方（フラットな ``holdings_count`` 等か、
``counts`` / ``references`` 等の入れ子か）は分割仕様では固定されて
いないため、件数の読み取りは妥当な命名ゆれを許容するヘルパー経由に
し、件数の値そのもの（種別ごとの行数）を仕様として固定する。

Red の確認（想定）: 現行コードには /api/v1/brokers の各エンドポイント
も設定画面の証券会社セクションも無いため、API テストは 404/405 で、
設定画面テストはセクション・フォーム・理由表示のアサーションで
失敗する想定。セットアップ由来のエラー（DB 接続・スキーマ）では
失敗しないこと。
"""

import re
from urllib.parse import quote

import pytest

BROKER = "テスト証券"
OTHER_BROKER = "他証券"


# ---------------------------------------------------------------- helpers


def _seed_broker(db, name=BROKER):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (name,))
    db.commit()


def _seed_holding(db, code="9999", broker=BROKER):
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price, shares)"
        " VALUES (%s, '特定', %s, 800, 100)",
        (code, broker),
    )
    db.commit()


def _seed_buy_lot(db, code="9999", broker=BROKER):
    db.execute("INSERT INTO buy_lots(code, broker) VALUES (%s, %s)", (code, broker))
    db.commit()


def _seed_sale(db, code="9999", broker=BROKER):
    db.execute("INSERT INTO sales(code, broker) VALUES (%s, %s)", (code, broker))
    db.commit()


def _seed_event(db, code="9999", broker=BROKER):
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, shares_before, shares_after)"
        " VALUES (%s, '特定', %s, 'buy', 'buy_lot', 1, 100, 0, 100)",
        (code, broker),
    )
    db.commit()


def _broker_url(name):
    return "/api/v1/brokers/" + quote(name, safe="")


def _ref_count(item, table):
    """1要素から種別ごとの参照件数を取り出す（命名ゆれを許容）。"""
    flat_keys = (f"{table}_count", f"{table}_refs", f"ref_{table}")
    for key in flat_keys:
        if isinstance(item.get(key), int):
            return item[key]
    if isinstance(item.get(table), int):
        return item[table]
    for nest_key in (
        "counts",
        "references",
        "reference_counts",
        "usage",
        "used_by",
        "refs",
    ):
        nested = item.get(nest_key)
        if isinstance(nested, dict):
            if isinstance(nested.get(table), int):
                return nested[table]
            for key in flat_keys:
                if isinstance(nested.get(key), int):
                    return nested[key]
    raise AssertionError(f"{table} の参照件数が要素から読み取れません: {item!r}")


def _detail_text(response):
    try:
        body = response.json()
    except ValueError:
        return response.text
    detail = body.get("detail", body) if isinstance(body, dict) else body
    return str(detail)


# ------------------------------------------------------------ GET (list)


def test_brokers_list_empty(client, db):
    r = client.get("/api/v1/brokers")
    assert r.status_code == 200
    assert r.json() == []


def test_brokers_list_returns_names_in_name_order(client, db):
    for name in ("C証券", "A証券", "B証券"):
        _seed_broker(db, name)
    r = client.get("/api/v1/brokers")
    assert r.status_code == 200
    names = [item["name"] for item in r.json()]
    assert names == ["A証券", "B証券", "C証券"]


def test_brokers_list_includes_zero_reference_counts(client, db):
    _seed_broker(db)
    r = client.get("/api/v1/brokers")
    assert r.status_code == 200
    (item,) = r.json()
    assert item["name"] == BROKER
    for table in ("holdings", "buy_lots", "sales", "holding_events"):
        assert _ref_count(item, table) == 0, table


def test_brokers_list_counts_references_per_table(client, db):
    _seed_broker(db)
    _seed_broker(db, OTHER_BROKER)
    _seed_holding(db, "9999", BROKER)
    _seed_holding(db, "9998", BROKER)
    _seed_buy_lot(db, "9999", BROKER)
    _seed_sale(db, "9999", BROKER)
    _seed_sale(db, "9998", BROKER)
    _seed_sale(db, "9997", BROKER)
    _seed_event(db, "9999", BROKER)
    # 他の証券会社の参照は混ざらない。
    _seed_holding(db, "9996", OTHER_BROKER)

    r = client.get("/api/v1/brokers")
    assert r.status_code == 200
    by_name = {item["name"]: item for item in r.json()}
    item = by_name[BROKER]
    assert _ref_count(item, "holdings") == 2
    assert _ref_count(item, "buy_lots") == 1
    assert _ref_count(item, "sales") == 3
    assert _ref_count(item, "holding_events") == 1
    other = by_name[OTHER_BROKER]
    assert _ref_count(other, "holdings") == 1
    assert _ref_count(other, "buy_lots") == 0
    assert _ref_count(other, "sales") == 0
    assert _ref_count(other, "holding_events") == 0


# ------------------------------------------------------------ POST (create)


def test_broker_create_returns_201_and_is_listed(client, db):
    r = client.post("/api/v1/brokers", json={"name": BROKER})
    assert r.status_code == 201
    assert r.json()["name"] == BROKER
    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert [row["name"] for row in rows] == [BROKER]
    names = [item["name"] for item in client.get("/api/v1/brokers").json()]
    assert names == [BROKER]


def test_broker_create_strips_surrounding_whitespace(client, db):
    r = client.post("/api/v1/brokers", json={"name": f"  {BROKER}  "})
    assert r.status_code == 201
    assert r.json()["name"] == BROKER
    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert [row["name"] for row in rows] == [BROKER]


@pytest.mark.parametrize("name", ["", "   ", " \t "])
def test_broker_create_rejects_empty_name(client, db, name):
    r = client.post("/api/v1/brokers", json={"name": name})
    assert r.status_code in (400, 422)
    assert db.execute("SELECT name FROM brokers").fetchall() == []


def test_broker_create_rejects_name_over_100_chars(client, db):
    r = client.post("/api/v1/brokers", json={"name": "あ" * 101})
    assert r.status_code in (400, 422)
    assert db.execute("SELECT name FROM brokers").fetchall() == []


def test_broker_create_accepts_name_of_exactly_100_chars(client, db):
    name = "あ" * 100
    r = client.post("/api/v1/brokers", json={"name": name})
    assert r.status_code == 201
    assert r.json()["name"] == name


def test_broker_create_duplicate_name_is_409(client, db):
    _seed_broker(db)
    r = client.post("/api/v1/brokers", json={"name": BROKER})
    assert r.status_code == 409
    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert len(rows) == 1


def test_broker_create_duplicate_after_stripping_is_409(client, db):
    _seed_broker(db)
    r = client.post("/api/v1/brokers", json={"name": f" {BROKER} "})
    assert r.status_code == 409


# ------------------------------------------------------------ PUT (rename)


def test_broker_rename_updates_master_and_propagates_to_all_tables(client, db):
    new_name = "改名証券"
    _seed_broker(db)
    _seed_holding(db, "9999", BROKER)
    _seed_buy_lot(db, "9999", BROKER)
    _seed_sale(db, "9999", BROKER)
    _seed_event(db, "9999", BROKER)

    r = client.put(_broker_url(BROKER), json={"name": new_name})
    assert r.status_code == 200
    assert r.json()["name"] == new_name

    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert [row["name"] for row in rows] == [new_name]
    for table in ("holdings", "buy_lots", "sales", "holding_events"):
        values = [
            row["broker"]
            for row in db.execute(f"SELECT broker FROM {table}").fetchall()
        ]
        assert values == [new_name], table
    names = [item["name"] for item in client.get("/api/v1/brokers").json()]
    assert names == [new_name]


def test_broker_rename_strips_surrounding_whitespace(client, db):
    _seed_broker(db)
    r = client.put(_broker_url(BROKER), json={"name": f"  {OTHER_BROKER}  "})
    assert r.status_code == 200
    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert [row["name"] for row in rows] == [OTHER_BROKER]


def test_broker_rename_missing_name_is_404(client, db):
    r = client.put(_broker_url("無い証券"), json={"name": OTHER_BROKER})
    assert r.status_code == 404
    assert db.execute("SELECT name FROM brokers").fetchall() == []


def test_broker_rename_to_existing_name_is_409_and_unchanged(client, db):
    _seed_broker(db)
    _seed_broker(db, OTHER_BROKER)
    _seed_holding(db, "9999", BROKER)
    r = client.put(_broker_url(BROKER), json={"name": OTHER_BROKER})
    assert r.status_code == 409
    names = sorted(
        row["name"] for row in db.execute("SELECT name FROM brokers").fetchall()
    )
    assert names == sorted([BROKER, OTHER_BROKER])
    row = db.execute("SELECT broker FROM holdings").fetchone()
    assert row["broker"] == BROKER


@pytest.mark.parametrize("name", ["", "   "])
def test_broker_rename_rejects_empty_name(client, db, name):
    _seed_broker(db)
    r = client.put(_broker_url(BROKER), json={"name": name})
    assert r.status_code in (400, 422)
    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert [row["name"] for row in rows] == [BROKER]


def test_broker_rename_rejects_name_over_100_chars(client, db):
    _seed_broker(db)
    r = client.put(_broker_url(BROKER), json={"name": "あ" * 101})
    assert r.status_code in (400, 422)
    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert [row["name"] for row in rows] == [BROKER]


# ------------------------------------------------------------ DELETE


def test_broker_delete_unused_returns_204_and_removes(client, db):
    _seed_broker(db)
    r = client.delete(_broker_url(BROKER))
    assert r.status_code == 204
    assert db.execute("SELECT name FROM brokers").fetchall() == []
    assert client.get("/api/v1/brokers").json() == []


def test_broker_delete_missing_name_is_404(client, db):
    r = client.delete(_broker_url("無い証券"))
    assert r.status_code == 404


def test_broker_delete_referenced_by_holding_is_409_with_reason(client, db):
    _seed_broker(db)
    _seed_holding(db, "9999", BROKER)
    _seed_holding(db, "9998", BROKER)
    r = client.delete(_broker_url(BROKER))
    assert r.status_code == 409
    detail = _detail_text(r)
    # 理由から、どの種別に何件使われているかが分かること。
    assert "2" in detail
    assert any(word in detail for word in ("holdings", "保有", "holding")), detail
    # 削除されていないこと。
    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert [row["name"] for row in rows] == [BROKER]


@pytest.mark.parametrize(
    "seeder, words",
    [
        (_seed_buy_lot, ("buy_lots", "買い", "buy")),
        (_seed_sale, ("sales", "売", "sale")),
        (_seed_event, ("holding_events", "イベント", "event")),
    ],
)
def test_broker_delete_referenced_by_each_table_is_409(client, db, seeder, words):
    _seed_broker(db)
    seeder(db, "9999", BROKER)
    r = client.delete(_broker_url(BROKER))
    assert r.status_code == 409
    detail = _detail_text(r)
    assert "1" in detail
    assert any(word in detail for word in words), detail
    rows = db.execute("SELECT name FROM brokers").fetchall()
    assert [row["name"] for row in rows] == [BROKER]


def test_broker_delete_reason_covers_all_reference_kinds(client, db):
    _seed_broker(db)
    _seed_holding(db, "9999", BROKER)
    _seed_sale(db, "9999", BROKER)
    _seed_sale(db, "9998", BROKER)
    r = client.delete(_broker_url(BROKER))
    assert r.status_code == 409
    detail = _detail_text(r)
    # 保有 1 件と売り 2 件の両方が理由から分かること。
    assert "1" in detail and "2" in detail
    assert any(word in detail for word in ("holdings", "保有", "holding"))
    assert any(word in detail for word in ("sales", "売", "sale"))


# ------------------------------------------------------------ settings page


def test_settings_page_has_broker_section_with_add_form(client, db):
    _seed_broker(db)
    _seed_broker(db, OTHER_BROKER)
    r = client.get("/settings")
    assert r.status_code == 200
    page = r.text
    # 「証券会社」セクション見出しがある。
    assert re.search(r"<h[234][^>]*>[^<]*証券会社", page), page
    # 登録済みの証券会社名が表示される。
    assert BROKER in page
    assert OTHER_BROKER in page
    # 追加フォーム: 証券会社名の入力欄と「証券会社の追加」ボタンがある。
    assert "証券会社の追加" in page
    assert re.search(r'<input[^>]*name="[^"]*broker[^"]*"', page), (
        "証券会社名の入力欄（broker を含む name 属性）がありません"
    )
    assert re.search(r"<button[^>]*>[^<]*証券会社の追加", page), (
        "「証券会社の追加」ボタンがありません"
    )


def test_settings_page_shows_reason_for_in_use_broker(client, db):
    _seed_broker(db)
    _seed_holding(db, "9999", BROKER)
    r = client.get("/settings")
    assert r.status_code == 200
    page = r.text
    assert BROKER in page
    # 使用中の証券会社には、削除できない理由の表示があること
    # （文言の細部は実装に委ねるため、理由らしい表示の存在で固定する）。
    assert re.search(
        r"削除でき(ません|ない)|削除不可|使用中|使用されているため|"
        r"参照されているため|紐づく[^<]{0,20}があるため",
        page,
    ), "使用中の証券会社への削除できない理由の表示がありません"


# ------------------------------------------ 422 failure dialog (regression)

GENERIC_BROKER_NAME_MESSAGE = "証券会社名は1文字以上100文字以内で入力してください"


def _show_broker_error_js(page):
    m = re.search(r"async function showBrokerError.*?^  }", page, re.S | re.M)
    assert m, "showBrokerError が設定画面にありません"
    return m.group(0)


def test_broker_error_dialog_uses_only_string_detail(client, db):
    # FastAPI の 422 では detail が検証エラーの配列になるため、それを
    # そのまま showDialog に渡すと「[object Object]」と表示される。
    # detail が文字列のときだけ使い、そうでない場合は利用者に分かる
    # 汎用文言に落とすこと。
    page = client.get("/settings").text
    js = _show_broker_error_js(page)
    assert "typeof" in js and "string" in js, js
    assert "d.detail ||" not in js, js
    assert GENERIC_BROKER_NAME_MESSAGE in page


def test_broker_add_whitespace_only_name_shows_understandable_message(client, db):
    # 空白のみの名前は追加フォームの required を通過し、JS が trim
    # して空文字を POST すると 422 になる到達経路がある。その場合で
    # も、失敗ダイアログには意味の分かる文言が出ること（API 側で
    # 422 になること自体は test_broker_create_rejects_empty_name が固定）。
    r = client.post("/api/v1/brokers", json={"name": "   "})
    assert r.status_code == 422
    assert isinstance(r.json().get("detail"), list)
    page = client.get("/settings").text
    js = _show_broker_error_js(page)
    assert "typeof" in js and "string" in js, js
    assert GENERIC_BROKER_NAME_MESSAGE in js or GENERIC_BROKER_NAME_MESSAGE in page
    # 追加フォーム側でも、空白のみの名前を送信前に弾けること:
    # 入力欄に空白以外を要求する pattern があるか、送信ハンドラが
    # 空文字を fetch 前に弾いていること。
    form_input = re.search(r"<input[^>]*name=\"broker_name\"[^>]*>", page)
    assert form_input, page
    handler = re.search(r"broker-form.*?addEventListener", page, re.S)
    has_pattern = "pattern=" in form_input.group(0) and r"\S" in form_input.group(0)
    has_js_guard = bool(handler) and "!name" in page
    assert has_pattern or has_js_guard, page
