"""Issue #629 優待メモの届いた日を複数登録できるようにする仕様テスト。

仕様（Issue #629）:
- 優待メモの申込書到着日・優待品到着日を複数登録できる。
  #625 の単一レコードのまま、日付配列カラムで持つ。
  テキスト連結・分解はしない。正規化して別テーブルにはしない。
- 表では時系列（古い順）で並べて表示する。
- 編集ダイアログは「＋」で日付欄を増やせる形。
- 既存の単一日付は配列要素として移行する。
- 合意した見え方以外は変えない（列構成・列名・他の項目は #625
  のまま）。

テスト作成担当の前提（実装担当への申し送り。列名・項目名と
端のケースは仕様文に無いため、ここで固定する）:
- benefits の列と API（BenefitMemoIn / BenefitMemoOut）の項目名は
  複数形 form_arrival_dates / item_arrival_dates に改め、単数形
  form_arrival_date / item_arrival_date は廃止する。列は
  date[]（NOT NULL、既定は空配列）。日付が無い状態は null では
  なく空配列 [] で表し、API でも [] を返す。
- 入力は日付の配列だけを受け付ける。連結テキスト
  （"2026-05-11,2026-10-19"）や単一の日付文字列、配列内の
  不正な日付は 422 で弾き、何も保存しない。
- 保存時に時系列（昇順）へ並べ替えて持ち、API・表・編集
  ダイアログの初期値はいずれもその順で出す。入力順のまま
  持たない。
- 部分更新は従来どおり: 送らなかった項目は残る。空配列 [] は
  その項目の日付をすべて消す。明示した null も従来どおり
  その項目だけを消し、空配列になる。
- サーバ側ソートのキーは複数形に合わせる。並びは表示の先頭
  （最も古い日付）で決め、日付なし（空配列）は従来どおり
  空として昇順の先頭に置く。単数形の旧キーは不正なキーとして
  初期順（銘柄コード昇順）にフォールバックする。
- 移行（0041 の次）: 既存の単一日付は要素1つの配列へ、null は
  空配列へ移す。他の項目は触らない。downgrade は最も古い
  日付を単数形の列へ戻す（2件目以降は戻り先が無く失われる）。
- 編集ダイアログは申込書到着日・優待品到着日のそれぞれに
  「＋」ボタンを置き、押すと空の日付欄が1つ増える。既存の
  日付は欄ごとに初期表示し、空欄は保存時に送らない
  （空欄だけなら空配列を送る）。
"""
import re
from datetime import date

from conftest import run_alembic, scratch_db_url, seed_stock_holding

# 現行 head。実装担当はこの上に移行マイグレーションを積む前提。
CURRENT_HEAD = "0041_benefit_single_record"

PLURAL_FIELDS = ("form_arrival_dates", "item_arrival_dates")
SINGULAR_FIELDS = ("form_arrival_date", "item_arrival_date")

# 入力はわざと時系列でない順にし、保存・表示で昇順になることを見る。
FORM_DATES_INPUT = ["2026-10-19", "2026-05-11"]
FORM_DATES = ["2026-05-11", "2026-10-19"]
ITEM_DATES_INPUT = ["2026-12-01", "2026-06-15", "2026-09-01"]
ITEM_DATES = ["2026-06-15", "2026-09-01", "2026-12-01"]


def _seed_target(db, code="1001", name="優待あり銘柄"):
    """保有中で優待「あり」の表示対象を置く。"""
    seed_stock_holding(db, code=code, name=name, benefit=5000)


def _put(client, code, payload):
    r = client.put(f"/api/v1/benefit-memos/{code}", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _columns(db, table="benefits"):
    rows = db.execute(
        "SELECT column_name, data_type, udt_name, is_nullable,"
        " column_default FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s",
        (table,)).fetchall()
    keys = ("column_name", "data_type", "udt_name", "is_nullable",
            "column_default")
    return {
        r["column_name"] if isinstance(r, dict) else r[0]:
        r if isinstance(r, dict) else dict(zip(keys, r))
        for r in rows
    }


def _benefit_row(db, code):
    return db.execute(
        "SELECT * FROM benefits WHERE code = %s", (code,)).fetchone()


def _iso_list(value):
    return [d.isoformat() if hasattr(d, "isoformat") else d
            for d in value]


# ------------------------------------------------------------ 移行


def test_migration_moves_single_dates_to_array_elements(scratch_db):
    conn = scratch_db
    url = scratch_db_url(conn.info.dbname)
    run_alembic(url, "upgrade", CURRENT_HEAD)
    # 両方の日付がある行 / 片方だけの行 / どちらも無い行。
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_type,"
        " form_arrival_date, application_deadline, item_arrival_date,"
        " application_status, memo)"
        " VALUES ('1111', 'あり', '申込型', '2026-05-11', '2026-06-30',"
        " '2026-07-01', '到着済', '頼んだ品物は牛肉')")
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_type,"
        " item_arrival_date, application_status)"
        " VALUES ('2222', 'あり', '自動送付型', '2026-06-15', '到着済')")
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES ('3333', 'あり', 1000)")
    conn.commit()

    run_alembic(url, "upgrade", "head")

    cols = _columns(conn)
    for field in PLURAL_FIELDS:
        assert field in cols, f"配列列 {field} が benefits にありません"
        # 日付配列カラムで持つ（テキスト連結ではない）。
        assert cols[field]["data_type"] == "ARRAY", field
        assert cols[field]["udt_name"] == "_date", field
        assert cols[field]["is_nullable"] == "NO", field
    for field in SINGULAR_FIELDS:
        assert field not in cols, f"単数形の旧列 {field} が残っています"
    # 別テーブルにはしない（優待まわりのテーブルは benefits だけ）。
    tables = {
        r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'"
            " AND table_name LIKE '%benefit%'").fetchall()
    }
    # 優待メモは benefits 1テーブル（#995 の取得実行テーブルは別）
    assert tables == {
        "benefits", "ai_benefit_fetch_runs",
        "ai_benefit_fetch_items"}, tables

    rows = {
        r[0]: r[1:]
        for r in conn.execute(
            "SELECT code, form_arrival_dates, item_arrival_dates,"
            " benefit_type, application_deadline, application_status,"
            " memo FROM benefits").fetchall()
    }
    # 既存の単一日付は配列要素として移る。他の項目は触らない。
    form, item, btype, deadline, status, memo = rows["1111"]
    assert _iso_list(form) == ["2026-05-11"]
    assert _iso_list(item) == ["2026-07-01"]
    assert btype == "申込型"
    assert str(deadline) == "2026-06-30"
    assert status == "到着済"
    assert memo == "頼んだ品物は牛肉"
    # 片方だけなら、無い方は空配列。
    form, item, btype, deadline, status, memo = rows["2222"]
    assert _iso_list(form) == []
    assert _iso_list(item) == ["2026-06-15"]
    assert btype == "自動送付型"
    # どちらも無い行は両方とも空配列（null ではない）。
    form, item = rows["3333"][0], rows["3333"][1]
    assert form == [] and item == []

    # 新規行は日付を指定しなければ空配列が既定になる。
    conn.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " VALUES ('4444', 'あり')")
    conn.commit()
    row = conn.execute(
        "SELECT form_arrival_dates, item_arrival_dates FROM benefits"
        " WHERE code = '4444'").fetchone()
    assert row[0] == [] and row[1] == []


def test_migration_downgrade_restores_earliest_date(scratch_db):
    conn = scratch_db
    url = scratch_db_url(conn.info.dbname)
    run_alembic(url, "upgrade", "head")
    conn.execute(
        "INSERT INTO benefits(code, benefit_status,"
        " form_arrival_dates, item_arrival_dates)"
        " VALUES ('1111', 'あり',"
        " ARRAY[DATE '2026-05-11', DATE '2026-10-19'],"
        " ARRAY[DATE '2026-07-01'])")
    conn.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " VALUES ('2222', 'あり')")
    conn.commit()

    run_alembic(url, "downgrade", CURRENT_HEAD)

    cols = _columns(conn)
    for field in SINGULAR_FIELDS:
        assert cols[field]["data_type"] == "date", field
    for field in PLURAL_FIELDS:
        assert field not in cols, field
    rows = {
        r[0]: (r[1], r[2])
        for r in conn.execute(
            "SELECT code, form_arrival_date, item_arrival_date"
            " FROM benefits").fetchall()
    }
    # 最も古い日付が単数形の列へ戻る。空配列は null へ戻る。
    assert str(rows["1111"][0]) == "2026-05-11"
    assert str(rows["1111"][1]) == "2026-07-01"
    assert rows["2222"] == (None, None)


def test_benefits_table_has_date_array_columns(db):
    cols = _columns(db)
    for field in PLURAL_FIELDS:
        assert field in cols, f"配列列 {field} が benefits にありません"
        assert cols[field]["data_type"] == "ARRAY", field
        assert cols[field]["udt_name"] == "_date", field
        assert cols[field]["is_nullable"] == "NO", field
    for field in SINGULAR_FIELDS:
        assert field not in cols, f"単数形の旧列 {field} が残っています"


# ------------------------------------------------------------ API


def test_benefit_memo_openapi_has_plural_fields_only(client):
    doc = client.get("/openapi.json").json()
    schemas = doc["components"]["schemas"]
    for name in ("BenefitMemoIn", "BenefitMemoOut"):
        props = schemas[name]["properties"]
        for field in PLURAL_FIELDS:
            assert field in props, f"{name} に {field} がありません"
            # 配列として公開される（テキストではない）。
            assert props[field].get("type") == "array" or any(
                part.get("type") == "array"
                for part in props[field].get("anyOf", [])
            ), f"{name}.{field} が配列型ではありません: {props[field]}"
        for field in SINGULAR_FIELDS:
            assert field not in props, \
                f"{name} に単数形の旧項目 {field} が残っています"


def test_benefit_memo_put_and_list_multiple_dates(client, db):
    _seed_target(db)
    _seed_target(db, code="1002", name="未入力銘柄")
    body = _put(client, "1001", {
        "benefit_type": "申込型",
        "form_arrival_dates": FORM_DATES_INPUT,
        "application_deadline": "2026-11-30",
        "item_arrival_dates": ITEM_DATES_INPUT,
        "application_status": "到着済",
    })
    # 時系列（昇順）で返る。単数形の項目は返らない。
    assert body["form_arrival_dates"] == FORM_DATES
    assert body["item_arrival_dates"] == ITEM_DATES
    for field in SINGULAR_FIELDS:
        assert field not in body, field

    rows = client.get("/api/v1/benefit-memos").json()
    listed = {row["code"]: row for row in rows}
    assert listed["1001"]["form_arrival_dates"] == FORM_DATES
    assert listed["1001"]["item_arrival_dates"] == ITEM_DATES
    # 未入力の対象は空配列で並ぶ（null ではない）。
    assert listed["1002"]["form_arrival_dates"] == []
    assert listed["1002"]["item_arrival_dates"] == []

    # DB でも日付配列として時系列で持つ。
    row = _benefit_row(db, "1001")
    assert _iso_list(row["form_arrival_dates"]) == FORM_DATES
    assert _iso_list(row["item_arrival_dates"]) == ITEM_DATES
    assert all(isinstance(d, date) for d in row["form_arrival_dates"])


def test_benefit_memo_dates_partial_update_and_clear(client, db):
    _seed_target(db)
    _put(client, "1001", {
        "form_arrival_dates": FORM_DATES,
        "item_arrival_dates": ITEM_DATES,
        "application_status": "到着済",
    })
    # 送らなかった項目は残る（申込状態だけ進める使い方）。
    body = _put(client, "1001", {"application_status": "配達待ち"})
    assert body["form_arrival_dates"] == FORM_DATES
    assert body["item_arrival_dates"] == ITEM_DATES
    # 1件だけの配列で上書きできる（年2回目を回す使い方）。
    body = _put(client, "1001",
                {"form_arrival_dates": ["2027-05-10"]})
    assert body["form_arrival_dates"] == ["2027-05-10"]
    assert body["item_arrival_dates"] == ITEM_DATES
    # 空配列はその項目の日付をすべて消す。
    body = _put(client, "1001", {"item_arrival_dates": []})
    assert body["item_arrival_dates"] == []
    assert body["form_arrival_dates"] == ["2027-05-10"]
    # 明示した null も従来どおりその項目だけを消し、空配列になる。
    body = _put(client, "1001", {"form_arrival_dates": None})
    assert body["form_arrival_dates"] == []
    row = _benefit_row(db, "1001")
    assert row["form_arrival_dates"] == []
    assert row["item_arrival_dates"] == []


def test_benefit_memo_dates_reject_text_and_invalid(client, db):
    _seed_target(db)
    _put(client, "1001", {"form_arrival_dates": FORM_DATES})
    # テキスト連結・単一文字列・配列内の不正日付は 422。
    for payload in (
            {"form_arrival_dates": "2026-05-11,2026-10-19"},
            {"form_arrival_dates": "2026-05-11"},
            {"item_arrival_dates": "2026-06-15 2026-09-01"},
            {"form_arrival_dates": ["2026-05-11", "2026-13-01"]},
            {"item_arrival_dates": ["not-a-date"]},
            {"form_arrival_dates": [20260511]},
    ):
        r = client.put("/api/v1/benefit-memos/1001", json=payload)
        assert r.status_code == 422, payload
    # 何も保存されていない。
    row = _benefit_row(db, "1001")
    assert _iso_list(row["form_arrival_dates"]) == FORM_DATES
    assert row["item_arrival_dates"] == []


# ------------------------------------------------------------ 画面


def _main_table(page):
    m = re.search(
        r'<table id="benefit-memos".*?</table>', page, re.S)
    assert m, "優待メモの表がありません"
    return m.group(0)


def _row_cells(table_html, code):
    m = re.search(
        r"<tr>(?:(?!</tr>).)*" + re.escape(code)
        + r"(?:(?!</tr>).)*</tr>", table_html, re.S)
    assert m, f"{code} の行がありません"
    return re.findall(r"<td[^>]*>(.*?)</td>", m.group(0), re.S)


def _cell_dates(cell_html):
    return re.findall(r"\d{4}-\d{2}-\d{2}", cell_html)


def test_benefit_memos_page_shows_dates_chronologically(client, db):
    _seed_target(db)
    _seed_target(db, code="1002", name="未入力銘柄")
    _put(client, "1001", {
        "benefit_type": "申込型",
        "form_arrival_dates": FORM_DATES_INPUT,
        "application_deadline": "2026-11-30",
        "item_arrival_dates": ITEM_DATES_INPUT,
        "application_status": "到着済",
    })
    page = client.get("/benefit-memos").text
    table = _main_table(page)
    # 列構成・列名は #625 のまま（合意した見え方以外は変えない）。
    thead = re.search(r"<thead>(.*?)</thead>", table, re.S).group(1)
    headers = [
        re.sub(r"<[^>]+>", "", th).strip()
        for th in re.findall(r"<th[^>]*>(.*?)</th>", thead, re.S)
    ]
    assert [h for h in headers if h] == [
        "銘柄", "株主番号", "型", "申込書が届いた日", "申込期限",
        "優待品が届いた日", "申込状態", "メモ",
    ]
    # 申込書が届いた日・優待品が届いた日のセルに、時系列で並ぶ。
    cells = _row_cells(table, "1001")
    assert _cell_dates(cells[3]) == FORM_DATES
    assert _cell_dates(cells[4]) == ["2026-11-30"]
    assert _cell_dates(cells[5]) == ITEM_DATES
    # 日付セルは折り返さない（.date クラス、従来どおり）。
    assert table.count('<td class="date">') >= 3
    # 未入力の行の日付セルは空。
    cells = _row_cells(table, "1002")
    assert _cell_dates(cells[3]) == []
    assert _cell_dates(cells[5]) == []

    # 行フラグメント（ソート・フィルタ後の差し替え）でも同じ。
    rows = client.get("/benefit-memos/rows").text
    cells = _row_cells(rows, "1001")
    assert _cell_dates(cells[3]) == FORM_DATES
    assert _cell_dates(cells[5]) == ITEM_DATES


def test_benefit_memos_page_editor_adds_date_fields(client, db):
    _seed_target(db)
    _put(client, "1001", {
        "form_arrival_dates": FORM_DATES,
        "item_arrival_dates": ITEM_DATES,
    })
    page = client.get("/benefit-memos").text
    # 編集ダイアログの初期値（EDITOR）に配列で渡る。
    assert '"form_arrival_dates": ["2026-05-11", "2026-10-19"]' in page
    assert ('"item_arrival_dates": '
            '["2026-06-15", "2026-09-01", "2026-12-01"]') in page
    for field in SINGULAR_FIELDS:
        # 複数形は単数形を部分文字列として含むため、単数形そのもの
        # （直後が s でない形）が残っていないことを見る。
        assert not re.search(field + r"(?!s)", page), field
    # 申込書到着日・優待品到着日のそれぞれに「＋」で日付欄を
    # 増やすボタンがある（ラベルは従来の呼称のまま）。
    for label in ("申込書到着日", "優待品到着日"):
        assert label in page, label
    # 共通ヘルパーで2項目分を作る実装でもよいので、出現は1つ以上。
    assert "＋" in page or "'+'" in page or '"+"' in page, \
        "「＋」で日付欄を増やすボタンが見当たりません"
    # 保存時は複数形の項目で配列を送る。
    assert "form_arrival_dates:" in page
    assert "item_arrival_dates:" in page


def test_benefit_memos_sort_by_earliest_arrival_date(client, db):
    # 8001 は最古が最も古いが最新は最も新しい。表示の先頭
    # （最古）で並べることを、最新で並べる場合と区別する。
    _seed_target(db, code="8001", name="複数日付銘柄")
    _put(client, "8001", {
        "form_arrival_dates": ["2026-12-01", "2026-01-01"],
        "item_arrival_dates": ["2026-12-15", "2026-01-15"],
    })
    _seed_target(db, code="8002", name="単一日付銘柄")
    _put(client, "8002", {
        "form_arrival_dates": ["2026-06-01"],
        "item_arrival_dates": ["2026-06-15"],
    })
    _seed_target(db, code="8003", name="日付なし銘柄")

    def codes(**params):
        rows = client.get("/benefit-memos/rows", params=params).text
        return re.findall(r"quote/(\d{4})", rows)

    # 日付なし（空配列）は空として先頭、その後は最古の日付順。
    assert codes(sort="form_arrival_dates", dir="asc") == [
        "8003", "8001", "8002"]
    assert codes(sort="item_arrival_dates", dir="asc") == [
        "8003", "8001", "8002"]
    assert codes(sort="form_arrival_dates", dir="desc") == [
        "8002", "8001", "8003"]
    # 単数形の旧キーは不正なキーとして初期順にフォールバックする。
    assert codes(sort="form_arrival_date", dir="asc") == [
        "8001", "8002", "8003"]
    assert codes(sort="item_arrival_date", dir="asc") == [
        "8001", "8002", "8003"]
    # ヘッダの data-sort も複数形に合わせる。
    page = client.get("/benefit-memos").text
    assert 'data-sort="form_arrival_dates"' in page
    assert 'data-sort="item_arrival_dates"' in page
    assert 'data-sort="form_arrival_date"' not in page
    assert 'data-sort="item_arrival_date"' not in page
