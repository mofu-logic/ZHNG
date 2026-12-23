"""Issue #657: 投資信託の分配金の取扱い・分配金を空で登録する。

仕様（ろじさん決定）:
- 分配金の取扱いと分配金は後から手入力する前提で、CSVインポート
  では入力しない（#655）。投入時に初期値（受取・0円）で埋めず、
  空（未設定、内部NULL、APIではnull）で登録する。
- 投資信託の追加でも同じ初期値埋めを外し、空で登録できる。
  追加フォームの初期表示も空。
- 表では空は空表示。カードの分配金1年分期待値の合計では空は
  0として扱う。
- 後から編集で取扱いを選択・分配金を入力でき、空へ戻すことも
  できる。
- 再インポートで既存行の取扱い・分配金を上書きしない。
- 同じファンド・証券会社・口座区分の複数行（受取／再投資の2行
  など）は空のまま複数行として登録・対応付けできる。未設定同士を
  重複として弾かない。取扱いが設定されている場合のみ、同じ
  取扱いの重複を弾く。
- 既存データは自動で空に戻さない（マイグレーションで既存値を
  消さない）。

補足仕様（ろじさん指摘）:
- 口座区分の「NISA 成長枠」「NISA つみたて枠」は証券会社固有
  表記なので、固定値以外を弾く形にしない。投資信託CSV
  インポートで口座区分が固定の許可リストに一致すればその値を
  入れ、一致しなければ失敗行にせず未設定（空、内部NULL、
  APIではnull）で取り込む。口座区分の列が無い・空の場合も
  初期値（特定等）で埋めず未設定とする。
- 表では空表示、後から編集で選択でき、編集で他の項目だけ
  直しても未設定が勝手に固定値へ変わらないよう選択肢に空を
  含める。
- 同じファンド・証券会社で口座区分未設定の複数行も重複として
  弾かず登録・対応付けできる。既存データは自動で空に戻さない。
"""

import io
import re

from conftest import run_alembic, scratch_db_url

BROKER = "テスト証券"
FUND = "テスト全世界株式ファンド"
PREVIOUS_HEAD = "0047_trust_distribution_course"


def _seed_broker(db):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (BROKER,))
    db.commit()


def _payload(**overrides):
    # 分配金の取扱い・分配金は既定では含めない（省略＝空）。
    payload = {
        "fund_name": FUND,
        "broker": BROKER,
        "account_type": "特定",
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


def _row(units, account_type="特定", fund=FUND):
    return f"{fund},{account_type},{units},21000,17000"


# ------------------------------------------------------ 追加（空で登録）

def test_create_omitted_distribution_fields_are_empty(client, db):
    _seed_broker(db)
    item = _create(client)
    # 初期値（受取・0円）で埋めず、APIではnull
    assert item["distribution_course"] is None
    assert item["monthly_distribution_yen"] is None
    # 内部もNULL
    row = db.execute(
        "SELECT distribution_course, monthly_distribution_yen"
        " FROM investment_trusts WHERE id = %s",
        (item["id"],)).fetchone()
    assert row["distribution_course"] is None
    assert row["monthly_distribution_yen"] is None
    # カードの合計では空は0として扱う
    view = client.get("/api/v1/investment-trusts").json()
    assert view["annual_distribution_yen"] == 0


def test_create_explicit_null_and_multiple_unset_rows_coexist(
        client, db):
    _seed_broker(db)
    # 明示的なnullでも登録でき、同じファンド・証券会社・
    # 口座区分の未設定同士は重複として弾かない
    created = [
        _create(client, units=units, distribution_course=None,
                monthly_distribution_yen=None)
        for units in (10000, 20000, 30000)
    ]
    assert len({i["id"] for i in created}) == 3
    items = _items(client)
    assert len(items) == 3
    assert all(i["distribution_course"] is None for i in items)
    assert all(i["monthly_distribution_yen"] is None for i in items)


def test_create_set_course_duplicate_rejected_but_unset_coexists(
        client, db):
    _seed_broker(db)
    _create(client, distribution_course="受取",
            monthly_distribution_yen=100)
    # 取扱いが設定されている場合のみ、同じ取扱いの重複を弾く
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(distribution_course="受取"))
    assert r.status_code == 409, r.text
    # 未設定は設定済みの行と並んで登録できる
    _create(client, distribution_course=None,
            monthly_distribution_yen=None)
    # もう一方の取扱いは登録でき、分配金だけ空にもできる
    item = _create(client, distribution_course="再投資",
                   monthly_distribution_yen=None)
    assert item["monthly_distribution_yen"] is None
    r = client.post("/api/v1/investment-trusts",
                    json=_payload(distribution_course="再投資"))
    assert r.status_code == 409, r.text
    # 未設定はさらに追加できる
    _create(client, distribution_course=None,
            monthly_distribution_yen=50)
    assert len(_items(client)) == 4


def test_invalid_course_and_negative_distribution_still_rejected(
        client, db):
    _seed_broker(db)
    # 空を許しても、許可リスト外・負の分配金は従来どおり弾く
    for overrides in ({"distribution_course": "現金"},
                      {"distribution_course": "受取",
                       "monthly_distribution_yen": -1},
                      # 手入力の口座区分は固定の許可リストか
                      # 空だけ（CSVの未知表記とは扱いが違う）
                      {"account_type": "一般"}):
        r = client.post("/api/v1/investment-trusts",
                        json=_payload(**overrides))
        assert r.status_code == 422, (overrides, r.text)


# ------------------------------------------------------------ 編集

def test_edit_sets_then_clears_distribution_fields(client, db):
    _seed_broker(db)
    item = _create(client)
    # 後から編集で取扱いを選択・分配金を入力できる
    r = _put(client, item["id"], distribution_course="再投資",
             monthly_distribution_yen=777)
    assert r.status_code == 200, r.text
    assert r.json()["distribution_course"] == "再投資"
    assert r.json()["monthly_distribution_yen"] == 777
    # 空へ戻すこともできる
    r = _put(client, item["id"], distribution_course=None,
             monthly_distribution_yen=None)
    assert r.status_code == 200, r.text
    assert r.json()["distribution_course"] is None
    assert r.json()["monthly_distribution_yen"] is None
    row = db.execute(
        "SELECT distribution_course, monthly_distribution_yen"
        " FROM investment_trusts WHERE id = %s",
        (item["id"],)).fetchone()
    assert row["distribution_course"] is None
    assert row["monthly_distribution_yen"] is None


def test_edit_unset_sibling_allowed_but_duplicate_course_rejected(
        client, db):
    _seed_broker(db)
    first = _create(client, units=10000)
    second = _create(client, units=20000)
    # 未設定同士が並んだまま、片方を空のまま編集できる
    r = _put(client, first["id"], units=15000,
             distribution_course=None, monthly_distribution_yen=None)
    assert r.status_code == 200, r.text
    # 片方に取扱いを設定できる
    r = _put(client, first["id"], units=15000,
             distribution_course="受取", monthly_distribution_yen=100)
    assert r.status_code == 200, r.text
    # もう片方を同じ取扱いにすると重複として弾く
    r = _put(client, second["id"], units=20000,
             distribution_course="受取", monthly_distribution_yen=200)
    assert r.status_code == 409, r.text
    # 空のままなら編集できる
    r = _put(client, second["id"], units=25000,
             distribution_course=None, monthly_distribution_yen=200)
    assert r.status_code == 200, r.text
    assert r.json()["distribution_course"] is None
    assert r.json()["monthly_distribution_yen"] == 200


# ------------------------------------------------- 表の表示とカード合計

def _row_cells(html, fund_name):
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        if fund_name in tr:
            return [re.sub(r"<[^>]+>", "", td).strip()
                    for td in re.findall(
                        r"<td[^>]*>(.*?)</td>", tr, re.S)]
    raise AssertionError(f"{fund_name} の行が見つからない")


def test_table_shows_empty_and_card_counts_empty_as_zero(client, db):
    _seed_broker(db)
    _create(client, fund_name="空のファンド", account_type=None)
    _create(client, fund_name="設定済みファンド",
            distribution_course="再投資",
            monthly_distribution_yen=777)
    # カードの分配金1年分期待値では空は0として扱う
    view = client.get("/api/v1/investment-trusts").json()
    assert view["annual_distribution_yen"] == 777 * 12
    page = client.get("/").text
    assert "¥9,324" in page
    # 表では空は空表示（「None」や「―」や0を出さない）
    rows = client.get("/investment-trusts/rows").text
    empty_cells = _row_cells(rows, "空のファンド")
    # 列順: ファンド/証券会社/口座区分/分配金の取扱い/保有口数/
    # 基準価額/評価額/平均取得額/損益/分配金/データ更新日/操作
    assert empty_cells[2] == ""  # 口座区分も空表示
    assert empty_cells[3] == ""
    assert empty_cells[9] == ""
    set_cells = _row_cells(rows, "設定済みファンド")
    assert set_cells[3] == "再投資"
    assert set_cells[9] == "777"


def test_rows_sort_with_empty_values(client, db):
    _seed_broker(db)
    _create(client, fund_name="空のファンド")
    _create(client, fund_name="受取ファンド",
            distribution_course="受取", monthly_distribution_yen=100)
    _create(client, fund_name="再投資ファンド",
            distribution_course="再投資",
            monthly_distribution_yen=None)
    # 空を含む行でも取扱い・分配金の並べ替えで落ちない
    for sort in ("account_type", "distribution_course",
                 "monthly_distribution_yen"):
        for direction in ("asc", "desc"):
            r = client.get("/investment-trusts/rows",
                           params={"sort": sort, "dir": direction})
            assert r.status_code == 200, (sort, direction, r.text)
            for fund in ("空のファンド", "受取ファンド",
                         "再投資ファンド"):
                assert fund in r.text


# ------------------------------------------------------ 追加フォーム

def test_add_form_initially_empty_and_empty_sends_null(client, db):
    _seed_broker(db)
    page = client.get("/").text
    dialog = re.search(
        r'id="trust-edit-dialog".*?</dialog>', page, re.S)
    assert dialog, "投資信託の追加ダイアログが見つからない"
    body = dialog.group(0)
    # 取扱いの初期表示は空（空の選択肢が先頭）
    select = re.search(
        r'<select name="distribution_course">(.*?)</select>',
        body, re.S)
    assert select, "分配金の取扱いの選択肢が見つからない"
    values = re.findall(r'<option value="([^"]*)"', select.group(1))
    assert values == ["", "受取", "再投資"]
    # 分配金の初期表示も空で、必須にしない
    monthly = re.search(
        r'<input[^>]*name="monthly_distribution_yen"[^>]*>', body)
    assert monthly, "分配金の入力欄が見つからない"
    assert 'value="0"' not in monthly.group(0)
    assert "required" not in monthly.group(0)
    # 口座区分の選択肢にも空を含め、初期表示は空（補足仕様。
    # 編集で他の項目だけ直しても未設定が固定値へ変わらない）
    account_select = re.search(
        r'<select name="account_type">(.*?)</select>', body, re.S)
    assert account_select, "口座区分の選択肢が見つからない"
    account_values = re.findall(
        r'<option value="([^"]*)"', account_select.group(1))
    assert account_values == [
        "", "特定", "NISA", "NISA 成長枠", "NISA つみたて枠", "普通"]
    # 追加時の初期値に受取・0円を埋めない
    assert "distribution_course: '受取'" not in page
    assert "monthly_distribution_yen: 0" not in page
    assert "account_type: '特定'" not in page
    # 空のまま保存したら0や空文字ではなくnullを送る
    # （共通ヘルパー strOrNull / numOrNull / intOrNull か、
    # 空ならnullにする変換を使う）
    assert re.search(
        r"distribution_course:\s*(?:strOrNull\(|"
        r"[^,]*?(?:\?\s*null|\|\|\s*null))", page, re.S), \
        "取扱いの空がnullとして送られない"
    assert re.search(
        r"monthly_distribution_yen:\s*(?:numOrNull\(|intOrNull\(|"
        r"[^,]*?(?:\?\s*null|\|\|\s*null))", page, re.S), \
        "分配金の空がnullとして送られない"
    assert re.search(
        r"account_type:\s*(?:strOrNull\(|"
        r"[^,]*?(?:\?\s*null|\|\|\s*null))", page, re.S), \
        "口座区分の空がnullとして送られない"
    # 空の既存行を編集で開いたときも欄は空になる
    # （nullをそのまま欄へ入れない）
    assert re.search(
        r"distribution_course[^\n;]*(?:\?\?|\|\|)\s*''",
        page), "編集時に空の取扱いが空欄にならない"
    assert re.search(
        r"(?:monthly_distribution_yen|values\[name\])"
        r"[^\n;]*(?:\?\?|\|\|)\s*''", page), \
        "編集時に空の分配金が空欄にならない"
    assert re.search(
        r"account_type[^\n;]*(?:\?\?|\|\|)\s*''",
        page), "編集時に空の口座区分が空欄にならない"



# ------------------------------------------------- 口座区分（補足仕様）

def test_create_omitted_or_null_account_type_is_empty(client, db):
    _seed_broker(db)
    # 省略しても初期値（特定）で埋めず空で登録できる
    payload = _payload()
    del payload["account_type"]
    r = client.post("/api/v1/investment-trusts", json=payload)
    assert r.status_code == 201, r.text
    assert r.json()["account_type"] is None
    # 明示的なnullでも登録でき、同じファンド・証券会社で
    # 口座区分未設定の複数行は重複として弾かない
    _create(client, account_type=None, units=20000)
    # 取扱いが同じでも、口座区分が未設定なら弾かない
    _create(client, account_type=None, units=30000,
            distribution_course="受取")
    _create(client, account_type=None, units=40000,
            distribution_course="受取")
    items = _items(client)
    assert len(items) == 4
    assert all(i["account_type"] is None for i in items)
    row = db.execute(
        "SELECT count(*) AS n FROM investment_trusts"
        " WHERE account_type IS NULL").fetchone()
    assert row["n"] == 4


def test_edit_account_type_set_clear_and_preserve_unset(client, db):
    _seed_broker(db)
    item = _create(client, account_type=None)
    # 他の項目だけ直しても未設定が固定値へ変わらない
    r = _put(client, item["id"], account_type=None, units=20000)
    assert r.status_code == 200, r.text
    assert r.json()["units"] == 20000
    assert r.json()["account_type"] is None
    # 後から編集で選択できる
    r = _put(client, item["id"], account_type="NISA 成長枠",
             units=20000)
    assert r.status_code == 200, r.text
    assert r.json()["account_type"] == "NISA 成長枠"
    # 空へ戻すこともできる
    r = _put(client, item["id"], account_type=None, units=20000)
    assert r.status_code == 200, r.text
    assert r.json()["account_type"] is None


def test_import_account_type_known_unknown_empty_and_absent(
        client, db):
    _seed_broker(db)
    # 固定の許可リストに一致すればその値を入れる。一致しない
    # 証券会社固有表記は失敗行にせず未設定で取り込む。空の
    # セルも初期値で埋めず未設定にする。
    r = _import(client, _csv(
        _row(10000, account_type="NISA 成長枠", fund="一致ファンド"),
        _row(10000, account_type="成長投資枠", fund="未知ファンド"),
        _row(20000, account_type="一般口座", fund="未知ファンド"),
        _row(10000, account_type="", fund="空セルファンド"),
    ))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 4, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = _items(client)
    by_fund = {}
    for i in items:
        by_fund.setdefault(i["fund_name"], []).append(i)
    assert by_fund["一致ファンド"][0]["account_type"] == "NISA 成長枠"
    # 同じファンド・証券会社で口座区分未設定の複数行になる
    unknown = by_fund["未知ファンド"]
    assert len(unknown) == 2
    assert all(i["account_type"] is None for i in unknown)
    assert {i["units"] for i in unknown} == {10000, 20000}
    assert by_fund["空セルファンド"][0]["account_type"] is None
    # 口座区分の列が無い（対応付けが無い）場合も未設定
    csv_text = (
        "ファンド名,保有口数,基準価額,平均取得額\n"
        "列なしファンド,10000,20000,16200\n")
    r = _import(client, csv_text, account_type_col="")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1, r.json()
    assert r.json()["failed"] == 0, r.json()
    item = next(i for i in _items(client)
                if i["fund_name"] == "列なしファンド")
    assert item["account_type"] is None


def test_reimport_matches_multiple_unset_account_rows(client, db):
    _seed_broker(db)
    # 口座区分未設定の既存行が複数あっても、未知表記のCSV
    # 複数行をそれぞれに対応付けできる
    first = _create(client, account_type=None, units=10000,
                    distribution_course="受取",
                    monthly_distribution_yen=100)
    second = _create(client, account_type=None, units=20000,
                     distribution_course="再投資",
                     monthly_distribution_yen=200)
    r = _import(client, _csv(
        _row(30000, account_type="成長投資枠"),
        _row(40000, account_type="つみたて投資枠"),
    ))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = {i["id"]: i for i in _items(client)}
    assert len(items) == 2
    # 口座区分は未設定のまま、取扱い・分配金も上書きしない
    assert items[first["id"]]["account_type"] is None
    assert items[first["id"]]["distribution_course"] == "受取"
    assert items[first["id"]]["monthly_distribution_yen"] == 100
    assert items[second["id"]]["account_type"] is None
    assert items[second["id"]]["distribution_course"] == "再投資"
    assert items[second["id"]]["monthly_distribution_yen"] == 200
    assert {i["units"] for i in items.values()} == {30000, 40000}


# ------------------------------------------------------------ CSV

def test_import_new_rows_are_empty_not_defaulted(client, db):
    _seed_broker(db)
    # 同じファンド・証券会社・口座区分の2行は、空のまま
    # 複数行として登録できる（受取／再投資を割り当てない）
    r = _import(client, _csv(_row(10000), _row(20000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = _items(client)
    assert {i["units"] for i in items} == {10000, 20000}
    assert all(i["distribution_course"] is None for i in items)
    assert all(i["monthly_distribution_yen"] is None for i in items)


def test_reimport_preserves_unset_and_set_values(client, db):
    _seed_broker(db)
    # 取扱いだけ空・分配金だけ空の行が並ぶ状態
    unset_course = _create(client, units=10000,
                           distribution_course=None,
                           monthly_distribution_yen=777)
    unset_amount = _create(client, units=20000,
                           distribution_course="受取",
                           monthly_distribution_yen=None)
    r = _import(client, _csv(_row(30000), _row(40000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = {i["id"]: i for i in _items(client)}
    assert len(items) == 2
    # 対応付けの順序によらず、既存行の取扱い・分配金は
    # 上書きされず、空は空のまま残る
    assert items[unset_course["id"]]["distribution_course"] is None
    assert items[unset_course["id"]]["monthly_distribution_yen"] == 777
    assert items[unset_amount["id"]]["distribution_course"] == "受取"
    assert items[unset_amount["id"]]["monthly_distribution_yen"] is None
    assert {i["units"] for i in items.values()} == {30000, 40000}


def test_reimport_matches_multiple_unset_rows(client, db):
    _seed_broker(db)
    # 未設定の既存行が複数あっても、CSVの複数行を
    # それぞれに対応付けできる
    first = _create(client, units=10000, monthly_distribution_yen=100)
    second = _create(client, units=20000, monthly_distribution_yen=200)
    r = _import(client, _csv(_row(30000), _row(40000)))
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2, r.json()
    assert r.json()["failed"] == 0, r.json()
    items = {i["id"]: i for i in _items(client)}
    assert len(items) == 2
    assert items[first["id"]]["distribution_course"] is None
    assert items[first["id"]]["monthly_distribution_yen"] == 100
    assert items[second["id"]]["distribution_course"] is None
    assert items[second["id"]]["monthly_distribution_yen"] == 200
    assert {i["units"] for i in items.values()} == {30000, 40000}


# ------------------------------------------------------ マイグレーション

def test_migration_preserves_existing_and_allows_null(scratch_db):
    conn = scratch_db
    url = scratch_db_url(conn.info.dbname)
    run_alembic(url, "upgrade", PREVIOUS_HEAD)
    for account, course, monthly in (
            ("特定", "受取", 777), ("NISA 成長枠", "再投資", 0)):
        conn.execute(
            "INSERT INTO investment_trusts(fund_name, broker,"
            " account_type, distribution_course, units,"
            " base_price_yen, base_date, avg_acquisition_amount_yen,"
            " monthly_distribution_yen)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (FUND, BROKER, account, course, 10000, 20000,
             "2026-12-20", 16200, monthly))
    conn.commit()

    run_alembic(url, "upgrade", "head")

    # 既存データは自動で空に戻さない（口座区分も含む）
    rows = conn.execute(
        "SELECT account_type, distribution_course,"
        " monthly_distribution_yen"
        " FROM investment_trusts"
        " ORDER BY monthly_distribution_yen DESC"
    ).fetchall()
    assert rows == [("特定", "受取", 777),
                    ("NISA 成長枠", "再投資", 0)]
    # 口座区分・分配金の取扱い・分配金ともNULLを許す
    nullable = dict(conn.execute(
        "SELECT column_name, is_nullable"
        " FROM information_schema.columns"
        " WHERE table_name = 'investment_trusts'"
        " AND column_name IN ('account_type',"
        " 'distribution_course',"
        " 'monthly_distribution_yen')").fetchall())
    assert nullable == {"account_type": "YES",
                        "distribution_course": "YES",
                        "monthly_distribution_yen": "YES"}
    # 同じキーで未設定の行を複数入れられる（DBでも弾かない）
    for units in (10000, 20000):
        conn.execute(
            "INSERT INTO investment_trusts(fund_name, broker,"
            " account_type, distribution_course, units,"
            " base_price_yen, base_date, avg_acquisition_amount_yen,"
            " monthly_distribution_yen)"
            " VALUES (%s, %s, NULL, NULL, %s, %s, %s, %s, NULL)",
            (FUND, BROKER, units, 20000,
             "2026-12-20", 16200))
    conn.commit()
    count = conn.execute(
        "SELECT count(*) FROM investment_trusts"
        " WHERE account_type IS NULL"
        " AND distribution_course IS NULL").fetchone()[0]
    assert count == 2
