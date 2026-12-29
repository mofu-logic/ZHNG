"""Issue #625 優待の手続きを単一レコードで管理する仕様テスト。

仕様（2026-12-21、ろじさん確定。Issue #625 コメントが正）:
- 履歴は取らない。銘柄に紐づいた単一レコードで、年2回は
  上書きで回す。テーブルは benefits 1つにまとめ、属性と
  手続きを分けない。
- 列の整理: 株主番号／型（自動送付型・申込型）／申込書到着日／
  申込期限／優待品到着日／申込状態（未申込／配達待ち／到着済の
  選択式）／メモ（自由記載）。
- 既存の2回分スロット（期限1/2、申込書到着日1/2、優待品
  到着日1/2、配達待ち、自由記述ステータス）は直近の回を
  単一レコードへ移行する。
- 優待メモ画面の列: 銘柄／株主番号／型／申込書が届いた日／
  申込期限／優待品が届いた日／申込状態／メモ。権利確定列・
  次に届く見込み・口座／証券会社は出さない。保有中の優待
  「あり／廃止」銘柄が自動で並ぶ。
- 申込期限は設定のアラート（benefit_deadline_alert_days）に使う。
- 自動送付型は届いた日で送付時期を管理し、申込型は申込書
  到着日と申込状態（配送状態。頼んだ品物はメモ）を管理する。

テスト作成担当の前提（実装担当への申し送り。列名・項目名は
仕様文に無いため、ここで固定する）:
- benefits の新列と API（BenefitMemoIn / BenefitMemoOut）の
  項目名は共通で shareholder_no（従来どおり）/ benefit_type /
  form_arrival_dates / application_deadline / item_arrival_dates /
  （届いた日の複数登録は Issue #629 で配列化）
  application_status / memo とする。旧列 deadline_1 / deadline_2 /
  form_arrival_1 / form_arrival_2 / item_arrival_1 /
  item_arrival_2 / delivery_waiting / handling_status と、API の
  旧項目（deadline_1 等・delivery_waiting・status・
  handling_status）は廃止する。優待の属性列（benefit_status /
  benefit_value / benefit_desc / benefit_record_months /
  benefit_official_url / created_on）は従来どおり残る。
- benefit_type は「自動送付型」「申込型」のどちらか、または
  未設定（null）。application_status は「未申込」「配達待ち」
  「到着済」のいずれか、または未設定（null）。範囲外の値は
  422 で弾き、何も保存しない。型と日付・状態の組み合わせ
  （自動送付型に申込期限がある等）は検証しない（運用で回す）。
- 更新は従来どおり部分更新: 送らなかった項目は残り、明示した
  null はその項目だけを消す。年2回目は同じレコードを上書き
  するので、行は増えず前回の値は残らない。
- 移行でいう「直近の回」は、漏れを防ぐため現行の表示する回と
  同じ選び方とする: 期限がある回は期限で選ぶ（今日以降で
  最も近い期限の回、両方とも過ぎていたら期限の遅い方）。
  期限が無い場合は申込書到着日・優待品到着日の遅い方がある回。
  選んだ回の3つの日付を組のまま移し、回を混ぜない。
- 移行時の型と申込状態は旧データから導く: 申込書到着日・
  申込期限・配達待ちのいずれかがあれば「申込型」、優待品
  到着日だけなら「自動送付型」、手がかりが無ければ未設定。
  申込状態は配達待ちなら「配達待ち」、選んだ回に優待品到着日
  があれば「到着済」、申込型でそのどちらでもなければ
  「未申込」、手がかりが無ければ未設定。自由記述ステータス
  （handling_status）はメモへ移す。
- 編集ダイアログの項目名は列の整理の呼称（株主番号／型／
  申込書到着日／申込期限／優待品到着日／申込状態／メモ）に
  合わせ、型と申込状態は選択式にする。
- 「配達待ちのみ」フィルタとサーバ側ソートは従来どおり残し、
  フィルタは application_status が「配達待ち」の行に効く。
  ソートキーは新項目名（benefit_type / form_arrival_dates /
  application_deadline / item_arrival_dates / application_status /
  memo 等）に合わせる。
"""
import re
from datetime import datetime, timedelta

from app.config import JST
from conftest import run_alembic, scratch_db_url, seed_stock_holding

# 現行 head。実装担当はこの上に移行マイグレーションを積む前提。
CURRENT_HEAD = "0040_candidate_judgment_to_stock"

NEW_FIELDS = (
    "shareholder_no", "benefit_type", "form_arrival_dates",
    "application_deadline", "item_arrival_dates",
    "application_status", "memo",
)
OLD_FIELDS = (
    "deadline_1", "deadline_2", "delivery_waiting", "status",
    "handling_status", "form_arrival_1", "form_arrival_2",
    "item_arrival_1", "item_arrival_2",
)
OLD_COLUMNS = tuple(f for f in OLD_FIELDS if f != "status")

FULL_MEMO = {
    "shareholder_no": "000123456",
    "benefit_type": "申込型",
    "form_arrival_dates": ["2026-05-11"],
    "application_deadline": "2026-06-30",
    "item_arrival_dates": [],
    "application_status": "配達待ち",
    "memo": "頼んだ品物は牛肉",
}


def _today():
    return datetime.now(JST).date()


def _in(days):
    return (_today() + timedelta(days=days)).isoformat()


def _seed_target(db, code="1001", name="優待あり銘柄", status="あり"):
    """保有中で優待「あり／廃止」の表示対象を置く。"""
    seed_stock_holding(db, code=code, name=name, benefit=5000)
    if status != "あり":
        db.execute(
            "UPDATE benefits SET benefit_status = %s WHERE code = %s",
            (status, code))
        db.commit()


def _put(client, code, payload):
    r = client.put(f"/api/v1/benefit-memos/{code}", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _columns(db, table="benefits"):
    rows = db.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s",
        (table,)).fetchall()
    if rows and isinstance(rows[0], dict):
        return {r["column_name"]: r["data_type"] for r in rows}
    return {r[0]: r[1] for r in rows}


def _iso_list(value):
    return [d.isoformat() for d in value]


def _benefit_row(db, code):
    row = db.execute(
        "SELECT * FROM benefits WHERE code = %s", (code,)).fetchone()
    return dict(row) if row is not None else None


# ------------------------------------------------------------ 移行


def test_migration_moves_latest_round_to_single_record(scratch_db):
    conn = scratch_db
    url = scratch_db_url(conn.info.dbname)
    run_alembic(url, "upgrade", CURRENT_HEAD)
    # 両方の回に将来の期限 -> 最も近い期限の回（1回目）を移す。
    # 遅い方の回を移すと近い期限が消えて漏れる。
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value,"
        " shareholder_no, deadline_1, deadline_2, delivery_waiting,"
        " handling_status, form_arrival_1, form_arrival_2)"
        " VALUES ('1111', 'あり', 3000, 'S-1111', '2099-04-30',"
        " '2099-10-31', false, 'カタログ選び', '2099-03-10',"
        " '2099-09-10')")
    # 両方の回とも過ぎている -> 期限の遅い回（2回目）を移す。
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, shareholder_no,"
        " deadline_1, deadline_2, delivery_waiting, handling_status,"
        " form_arrival_1, form_arrival_2,"
        " item_arrival_1, item_arrival_2)"
        " VALUES ('2222', 'あり', 'S-2222', '2025-05-31',"
        " '2025-11-30', false, '商品券', '2025-04-10', '2025-10-10',"
        " '2025-06-01', '2025-12-01')")
    # 期限が無い自動送付型 -> 優待品到着日の遅い回を移す。
    conn.execute(
        "INSERT INTO benefits(code, benefit_status,"
        " item_arrival_1, item_arrival_2)"
        " VALUES ('3333', 'あり', '2025-06-15', '2025-12-15')")
    # 配達待ち（申し込んだ時点で期限は消す運用）-> 配達待ちへ。
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, shareholder_no,"
        " delivery_waiting, handling_status, form_arrival_1)"
        " VALUES ('4444', '廃止', 'S-4444', true, '牛肉を注文',"
        " '2026-05-11')")
    # 手続きの記録が何も無い -> 型も申込状態も未設定のまま。
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES ('5555', 'あり', 1000)")
    # 2回目だけに記録がある -> その回を移す。
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, deadline_2,"
        " form_arrival_2)"
        " VALUES ('6666', 'あり', '2099-10-31', '2099-09-10')")
    conn.commit()

    run_alembic(url, "upgrade", "head")

    cols = _columns(conn)
    for field in NEW_FIELDS:
        assert field in cols, f"新列 {field} が benefits にありません"
    for field in OLD_COLUMNS:
        assert field not in cols, f"旧列 {field} が残っています"
    # 属性と手続きは benefits 1テーブルに同居する（属性列は残る）。
    for field in ("benefit_status", "benefit_value", "benefit_desc",
                  "benefit_record_months", "benefit_official_url"):
        assert field in cols, field

    rows = {
        r[0]: r[1:]
        for r in conn.execute(
            "SELECT code, shareholder_no, benefit_type,"
            " form_arrival_dates, application_deadline,"
            " item_arrival_dates, application_status, memo,"
            " benefit_status, benefit_value FROM benefits").fetchall()
    }
    assert set(rows) == {"1111", "2222", "3333", "4444", "5555", "6666"}

    no, btype, form, deadline, item, status, memo, bstatus, value = \
        rows["1111"]
    assert no == "S-1111"
    assert btype == "申込型"
    assert _iso_list(form) == ["2099-03-10"]
    assert str(deadline) == "2099-04-30"
    assert item == []
    assert status == "未申込"
    assert memo == "カタログ選び"  # 自由記述ステータスはメモへ
    assert bstatus == "あり" and float(value) == 3000

    no, btype, form, deadline, item, status, memo, _, _ = rows["2222"]
    assert no == "S-2222"
    assert btype == "申込型"
    assert _iso_list(form) == ["2025-10-10"]
    assert str(deadline) == "2025-11-30"
    assert _iso_list(item) == ["2025-12-01"]
    assert status == "到着済"
    assert memo == "商品券"

    no, btype, form, deadline, item, status, memo, _, _ = rows["3333"]
    assert btype == "自動送付型"
    assert form == [] and deadline is None
    assert _iso_list(item) == ["2025-12-15"]
    assert status == "到着済"
    assert memo is None

    no, btype, form, deadline, item, status, memo, bstatus, _ = \
        rows["4444"]
    assert no == "S-4444"
    assert btype == "申込型"
    assert _iso_list(form) == ["2026-05-11"]
    assert deadline is None and item == []
    assert status == "配達待ち"
    assert memo == "牛肉を注文"
    assert bstatus == "廃止"

    no, btype, form, deadline, item, status, memo, _, value = \
        rows["5555"]
    assert no is None and btype is None and status is None
    assert form == [] and deadline is None and item == []
    assert memo is None
    assert float(value) == 1000

    _, btype, form, deadline, item, status, _, _, _ = rows["6666"]
    assert btype == "申込型"
    assert _iso_list(form) == ["2099-09-10"]
    assert str(deadline) == "2099-10-31"
    assert item == []
    assert status == "未申込"


def test_benefits_table_has_single_record_columns(db):
    cols = _columns(db)
    for field in NEW_FIELDS:
        assert field in cols, f"新列 {field} が benefits にありません"
    for field in OLD_COLUMNS:
        assert field not in cols, f"旧列 {field} が残っています"
    # 届いた日は date[] 配列（Issue #629）。
    assert cols["form_arrival_dates"] == "ARRAY"
    assert cols["application_deadline"] == "date"
    assert cols["item_arrival_dates"] == "ARRAY"


# ------------------------------------------------------------ API


def test_benefit_memo_openapi_has_new_fields_only(client):
    doc = client.get("/openapi.json").json()
    schemas = doc["components"]["schemas"]
    for name in ("BenefitMemoIn", "BenefitMemoOut"):
        props = schemas[name]["properties"]
        for field in NEW_FIELDS:
            assert field in props, f"{name} に {field} がありません"
        for field in OLD_FIELDS:
            assert field not in props, f"{name} に旧項目 {field} が残っています"


def test_benefit_memo_put_and_list_single_record(client, db):
    _seed_target(db)
    _seed_target(db, code="1002", name="廃止銘柄", status="廃止")
    body = _put(client, "1001", FULL_MEMO)
    assert body["code"] == "1001"
    assert body["name"] == "優待あり銘柄"
    for field, value in FULL_MEMO.items():
        assert body[field] == value, field
    for field in OLD_FIELDS:
        assert field not in body, field

    rows = client.get("/api/v1/benefit-memos").json()
    assert [row["code"] for row in rows] == ["1001", "1002"]
    listed = {row["code"]: row for row in rows}
    for field, value in FULL_MEMO.items():
        assert listed["1001"][field] == value, field
    # 未入力の対象は全項目が未設定で並ぶ（届いた日は空配列）。
    for field in NEW_FIELDS:
        expected = [] if field.endswith("_dates") else None
        assert listed["1002"][field] == expected, field

    row = _benefit_row(db, "1001")
    assert row["shareholder_no"] == "000123456"
    assert row["benefit_type"] == "申込型"
    assert _iso_list(row["form_arrival_dates"]) == ["2026-05-11"]
    assert row["application_deadline"].isoformat() == "2026-06-30"
    assert row["item_arrival_dates"] == []
    assert row["application_status"] == "配達待ち"
    assert row["memo"] == "頼んだ品物は牛肉"


def test_benefit_memo_list_targets_held_ari_haishi_only(client, db):
    _seed_target(db, code="1001", name="あり保有銘柄")
    _seed_target(db, code="1002", name="廃止保有銘柄", status="廃止")
    # 保有中でも優待「なし」「未設定」は並ばない。
    _seed_target(db, code="1003", name="なし保有銘柄", status="なし")
    _seed_target(db, code="1004", name="未設定保有銘柄", status="未設定")
    # 優待「あり」でも保有していなければ並ばない。
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('1005', 'あり非保有銘柄', '東証')")
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES ('1005', 'あり', 3000)")
    db.commit()

    rows = client.get("/api/v1/benefit-memos").json()
    assert [row["code"] for row in rows] == ["1001", "1002"]
    page = client.get("/benefit-memos").text
    assert "あり保有銘柄" in page
    assert "廃止保有銘柄" in page
    for name in ("なし保有銘柄", "未設定保有銘柄", "あり非保有銘柄"):
        assert name not in page, name


def test_benefit_memo_second_round_overwrites_same_record(client, db):
    """年2回目は上書きで回す: 行は増えず、前回の値は残らない。"""
    _seed_target(db)
    _put(client, "1001", FULL_MEMO)
    second = {
        "shareholder_no": "000123456",
        "benefit_type": "申込型",
        "form_arrival_dates": ["2026-10-19"],
        "application_deadline": "2026-11-30",
        "item_arrival_dates": [],
        "application_status": "未申込",
        "memo": None,
    }
    body = _put(client, "1001", second)
    for field, value in second.items():
        assert body[field] == value, field
    count = db.execute(
        "SELECT count(*) c FROM benefits WHERE code = '1001'"
    ).fetchone()["c"]
    assert count == 1
    row = _benefit_row(db, "1001")
    assert _iso_list(row["form_arrival_dates"]) == ["2026-10-19"]
    assert row["application_status"] == "未申込"
    assert row["memo"] is None  # 前回の頼んだ品物は残らない


def test_benefit_memo_partial_update_and_explicit_null(client, db):
    _seed_target(db)
    _put(client, "1001", FULL_MEMO)
    # 送らなかった項目は残る（申込状態だけ進める使い方）。
    body = _put(client, "1001", {"application_status": "到着済",
                                 "item_arrival_dates": ["2026-07-01"]})
    assert body["application_status"] == "到着済"
    assert body["item_arrival_dates"] == ["2026-07-01"]
    assert body["shareholder_no"] == FULL_MEMO["shareholder_no"]
    assert body["application_deadline"] == "2026-06-30"
    assert body["memo"] == "頼んだ品物は牛肉"
    # 明示した null はその項目だけを消す。
    body = _put(client, "1001", {"application_deadline": None,
                                 "benefit_type": None})
    assert body["application_deadline"] is None
    assert body["benefit_type"] is None
    assert body["application_status"] == "到着済"
    assert body["form_arrival_dates"] == ["2026-05-11"]


def test_benefit_memo_type_and_status_are_selective(client, db):
    _seed_target(db)
    # 型は自動送付型・申込型の2択、申込状態は3択。
    for btype in ("自動送付型", "申込型"):
        assert _put(client, "1001", {"benefit_type": btype})[
            "benefit_type"] == btype
    for status in ("未申込", "配達待ち", "到着済"):
        assert _put(client, "1001", {"application_status": status})[
            "application_status"] == status
    # 範囲外（旧い言い方・自由記述）は 422 で、何も保存しない。
    _put(client, "1001", {"benefit_type": "申込型",
                          "application_status": "未申込"})
    for payload in ({"benefit_type": "自動配送型"},
                    {"benefit_type": "ギフト型"},
                    {"application_status": "申込済"},
                    {"application_status": "カタログ選び"},
                    {"application_deadline": "2026-13-01"}):
        r = client.put("/api/v1/benefit-memos/1001", json=payload)
        assert r.status_code == 422, payload
    row = _benefit_row(db, "1001")
    assert row["benefit_type"] == "申込型"
    assert row["application_status"] == "未申込"
    assert row["application_deadline"] is None


def test_benefit_memo_auto_delivery_managed_by_arrival_date(client, db):
    """自動送付型は届いた日（優待品到着日）で送付時期を管理する。"""
    _seed_target(db)
    body = _put(client, "1001", {
        "benefit_type": "自動送付型",
        "item_arrival_dates": ["2026-06-15"],
        "application_status": "到着済",
    })
    assert body["benefit_type"] == "自動送付型"
    assert body["item_arrival_dates"] == ["2026-06-15"]
    assert body["form_arrival_dates"] == []
    assert body["application_deadline"] is None
    page = client.get("/benefit-memos").text
    assert "自動送付型" in page
    assert "2026-06-15" in page


def test_benefit_memo_put_unknown_code_is_404(client, db):
    _seed_target(db)
    r = client.put("/api/v1/benefit-memos/0000",
                   json={"memo": "対象なし"})
    assert r.status_code == 404
    assert _benefit_row(db, "0000") is None


# ------------------------------------------------------------ 画面


def _main_table(page):
    m = re.search(
        r'<table id="benefit-memos".*?</table>', page, re.S)
    assert m, "優待メモの表がありません"
    return m.group(0)


def _headers(table_html):
    thead = re.search(r"<thead>(.*?)</thead>", table_html, re.S).group(1)
    return [
        re.sub(r"<[^>]+>", "", th).strip()
        for th in re.findall(r"<th[^>]*>(.*?)</th>", thead, re.S)
    ]


def test_benefit_memos_page_columns(client, db):
    _seed_target(db)
    _put(client, "1001", FULL_MEMO)
    page = client.get("/benefit-memos").text
    table = _main_table(page)
    headers = [h for h in _headers(table) if h]
    assert headers == [
        "銘柄", "株主番号", "型", "申込書が届いた日", "申込期限",
        "優待品が届いた日", "申込状態", "メモ",
    ]
    # 権利確定・次に届く見込み・口座／証券会社は出さない。
    for label in ("権利確定", "次に届く", "見込み", "口座", "証券会社"):
        assert label not in table, label
    # 値がそのまま並ぶ（銘柄はコードと名前）。
    assert "1001" in table
    assert "優待あり銘柄" in table
    assert "000123456" in table
    assert "申込型" in table
    assert "2026-05-11" in table
    assert "2026-06-30" in table
    assert "配達待ち" in table
    assert "頼んだ品物は牛肉" in table
    # 日付セルは折り返さない（.date クラス、従来どおり）。
    assert '<td class="date">2026-05-11</td>' in table
    # 申込期限（2026-06-30、期限切れ）は注意色タグで目立たせる
    # （従来の見え方。レビュー所見 R1 の回帰防止）。
    assert ('<td class="date"><span class="tag attention">'
            '2026-06-30</span></td>') in table


def test_benefit_memos_page_editor_is_single_record(client, db):
    _seed_target(db)
    _put(client, "1001", FULL_MEMO)
    page = client.get("/benefit-memos").text
    # 編集は単一レコードの項目だけ。型と申込状態は選択式。
    for label in ("株主番号", "型", "申込書到着日", "申込期限",
                  "優待品到着日", "申込状態", "メモ",
                  "自動送付型", "申込型",
                  "未申込", "配達待ち", "到着済"):
        assert label in page, label
    # 2回分スロットと自由記述ステータスの入力は残らない。
    for label in ("期限2", "申込書到着日2", "優待品到着日2",
                  "ステータス"):
        assert label not in page, label
    # "status" は画面の JS（r.status 等）にも出るため対象外。
    for field in OLD_FIELDS:
        if field != "status":
            assert field not in page, field


def test_benefit_memos_waiting_filter_and_sort(client, db):
    _seed_target(db, code="1001", name="配達待ち銘柄")
    _put(client, "1001", {"benefit_type": "申込型",
                          "application_status": "配達待ち",
                          "application_deadline": _in(20)})
    _seed_target(db, code="1002", name="未申込銘柄")
    _put(client, "1002", {"benefit_type": "申込型",
                          "application_status": "未申込",
                          "application_deadline": _in(5)})
    _seed_target(db, code="1003", name="到着済銘柄")
    _put(client, "1003", {"benefit_type": "自動送付型",
                          "application_status": "到着済",
                          "item_arrival_dates": [_in(-10)]})

    # 「配達待ちのみ」は申込状態が配達待ちの行だけに絞る。
    rows = client.get("/benefit-memos/rows",
                      params={"waiting": "1"}).text
    assert "配達待ち銘柄" in rows
    assert "未申込銘柄" not in rows
    assert "到着済銘柄" not in rows

    # 申込期限で並べ替えられる（期限なしは空として先頭、昇順）。
    rows = client.get(
        "/benefit-memos/rows",
        params={"sort": "application_deadline", "dir": "asc"}).text
    assert rows.index("到着済銘柄") < rows.index("未申込銘柄") \
        < rows.index("配達待ち銘柄")
    rows = client.get(
        "/benefit-memos/rows",
        params={"sort": "application_deadline", "dir": "desc"}).text
    assert rows.index("配達待ち銘柄") < rows.index("未申込銘柄") \
        < rows.index("到着済銘柄")


# ------------------------------------------------------- 期限アラート


def test_application_deadline_cell_attention_tag(client, db):
    # レビュー所見 R1 の回帰防止: 申込期限が設定日数以内
    # （期限切れを含む）の行では、期限セルの値に注意色タグを
    # 付ける（従来の見え方）。遠い期限・期限なしは素のセル。
    _seed_target(db, code="1001", name="期限近い銘柄")
    _put(client, "1001", {"benefit_type": "申込型",
                          "application_status": "未申込",
                          "application_deadline": _in(5)})
    _seed_target(db, code="1002", name="期限遠い銘柄")
    _put(client, "1002", {"benefit_type": "申込型",
                          "application_status": "未申込",
                          "application_deadline": _in(40)})
    _seed_target(db, code="1003", name="期限切れ銘柄")
    _put(client, "1003", {"benefit_type": "申込型",
                          "application_status": "未申込",
                          "application_deadline": _in(-3)})

    # 既定30日以内: 近い期限と期限切れにタグ、遠い期限は素のセル。
    for path in ("/benefit-memos", "/benefit-memos/rows"):
        page = client.get(path).text
        assert (f'<td class="date"><span class="tag attention">'
                f'{_in(5)}</span></td>') in page, path
        assert (f'<td class="date"><span class="tag attention">'
                f'{_in(-3)}</span></td>') in page, path
        assert f'<td class="date">{_in(40)}</td>' in page, path
        assert "tag attention" not in page.split(_in(40))[0].rsplit(
            "<td", 1)[-1], path

    # 設定を狭めると、範囲外になった期限のタグは外れる
    # （期限切れは残り日数が負のため常に対象）。
    r = client.put("/api/v1/settings", json={
        "tax_rate_pct": 20.315, "target_dividend_total": 1200000,
        "target_yield_buy_pct": 3.0, "target_yield_now_pct": 3.5,
        "target_yield_portfolio_pct": 4.0,
        "benefit_deadline_alert_days": 3})
    assert r.status_code == 200, r.text
    page = client.get("/benefit-memos").text
    assert f'<td class="date">{_in(5)}</td>' in page
    assert (f'<td class="date"><span class="tag attention">'
            f'{_in(-3)}</span></td>') in page


def test_application_deadline_drives_alerts(client, db):
    _seed_target(db, code="1001", name="期限近い銘柄")
    _put(client, "1001", {"benefit_type": "申込型",
                          "application_status": "未申込",
                          "application_deadline": _in(5)})
    _seed_target(db, code="1002", name="期限遠い銘柄")
    _put(client, "1002", {"benefit_type": "申込型",
                          "application_status": "未申込",
                          "application_deadline": _in(40)})
    _seed_target(db, code="1003", name="期限なし銘柄")
    _put(client, "1003", {"benefit_type": "自動送付型",
                          "item_arrival_dates": [_in(-10)],
                          "application_status": "到着済"})

    # 既定30日以内（期限切れ含む）の申込期限だけがアラートになる。
    page = client.get("/benefit-memos").text
    top = page.split('<table id="benefit-memos">')[0]
    assert "優待期限アラート" in top
    assert "期限近い銘柄" in top
    assert _in(5) in top
    assert _in(40) not in top
    assert "期限2" not in page
    summary = client.get("/summary").text
    assert "優待期限アラート" in summary
    assert _in(5) in summary
    assert _in(40) not in summary

    # 期限を過ぎてもアラートは残り、設定を狭めると消える。
    _put(client, "1001", {"application_deadline": _in(-3)})
    top = client.get("/benefit-memos").text.split(
        '<table id="benefit-memos">')[0]
    assert _in(-3) in top
    _put(client, "1001", {"application_deadline": _in(10)})
    r = client.put("/api/v1/settings", json={
        "tax_rate_pct": 20.315, "target_dividend_total": 1200000,
        "target_yield_buy_pct": 3.0, "target_yield_now_pct": 3.5,
        "target_yield_portfolio_pct": 4.0,
        "benefit_deadline_alert_days": 7})
    assert r.status_code == 200, r.text
    page = client.get("/benefit-memos").text
    assert 'id="benefit-deadline-alerts" hidden' in page
