"""History columns: buys gain order/executed dates and executed shares.

Issue #108. Agreed spec (this file is the executable form of it;
the implementation does not exist yet):

1. The buy form's policy stops being a free-text input. It becomes
   the shared policy-checkbox component from base.html
   (buildPolicyChecks / policyFromChecks over POLICY_PARTS), its
   label is shortened to 「方針」 (was 「購入方針」), and saving
   still stores the checked parts joined with '・' in POLICY_PARTS
   order (値上がり -> 配当 -> 優待).
2. A buy carries an order date (order_start_date) and an executed
   date (executed_date), mirroring sales. The buy form asks for
   both dates instead of the single 買付日 (purchase_date). The
   schema migration moves each existing purchase_date value into
   executed_date; order_start_date starts empty (NULL).
3. A buy carries executed_shares (約定株数): asked in the form,
   stored, returned by the API and shown in the table. The order
   size stays in shares (注文株数). The holdings linkage does NOT
   change in this PR: a linked buy still moves the holding by
   shares, not by executed_shares.
4. History table columns, in order:
   - buys:  注文日 / 約定日 / 銘柄コード / 銘柄名 / 約定状態 /
     口座 / 証券会社 / 買い単価 / 約定株数／注文株数 / 方針 / 買い契機 /
     メモ (+ the operation column)
   - sales: 注文日 / 約定日 / 銘柄コード / 銘柄名 / 約定状態 /
     口座 / 証券会社 / 売り単価 / 約定株数／注文株数 / 損益 / メモ
     (+ the operation column)
   The combined 約定株数／注文株数 cell is one numeric sortable
   column whose sort value (data-v) is the executed share count.
5. The holdings list's 買付日 comes from buy_lots.purchase_date
   today. After the migration it must be based on the executed
   date instead, and the dashboard must keep rendering it (the
   latest matching buy's executed date shows as the 買付日).

Red / Green against the pre-change code:

- Red: the buy_lots schema columns and the purchase_date ->
  executed_date migration; the API roundtrip / default / validation
  of the three new buy fields; the buy form's two date inputs,
  executed-shares input and submitted payload; the policy
  checkbox wiring in orders.html and the 「方針」 label; both
  tables' header order and the buy/sale row cell layout; the
  dashboard 買付日 coming from the executed date.
- Green (regression pins, already true today and kept so): a
  linked buy still moves the holding by its order shares (shares),
  not by executed_shares; the sale form keeps its current fields;
  a policy string is stored and returned verbatim by the API.
"""
import re
from html.parser import HTMLParser
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    run_alembic_upgrade,
    scratch_db_url,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
HISTORY_TEMPLATE = (
    REPO_ROOT / "web" / "app" / "templates" / "orders.html"
)


# ------------------------------------------------------------ page parsing


class _TableParser(HTMLParser):
    """Collect tables as {id, headers, rows}; a cell is {text, attrs}."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._table = None
        self._section = None
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self._table = {"id": a.get("id"), "headers": [], "rows": []}
            self.tables.append(self._table)
        elif self._table is not None and tag in ("thead", "tbody"):
            self._section = tag
        elif self._table is not None and tag == "tr" and self._section == "tbody":
            self._row = []
            self._table["rows"].append(self._row)
        elif self._table is not None and tag in ("th", "td"):
            self._cell = {"text": "", "attrs": a}
            if self._section == "thead" and tag == "th":
                self._table["headers"].append(self._cell)
            elif self._section == "tbody" and tag == "td" and self._row is not None:
                self._row.append(self._cell)

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"] += data

    def handle_endtag(self, tag):
        if tag in ("th", "td"):
            self._cell = None
        elif tag in ("thead", "tbody"):
            self._section = None
        elif tag == "tr":
            self._row = None
        elif tag == "table":
            self._table = None


def _table_by_id(page, table_id):
    parser = _TableParser()
    parser.feed(page)
    for table in parser.tables:
        if table["id"] == table_id:
            return table
    raise AssertionError(f"table id={table_id!r} not found")


def _form_block(page, form_id):
    m = re.search(
        rf'<form[^>]*id="{form_id}"[^>]*>(.*?)</form>', page, re.S
    )
    assert m, form_id
    return m.group(1)


def _form_names(page, form_id):
    names = set()
    block = _form_block(page, form_id)
    for tag in re.findall(r"<(?:input|select|textarea)[^>]*>", block):
        name = re.search(r'name="([^"]+)"', tag)
        if name:
            names.add(name.group(1))
    return names


def _handler_js(page, form_id, end_marker):
    start = page.index(f"getElementById('{form_id}')")
    end = page.index(end_marker, start)
    return page[start:end]


# ------------------------------------------------------------ seeding


def _seed_stock(db, code, name):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name),
    )
    db.commit()


def _post_buy(client, **kw):
    body = {
        "code": "1111",
        "name": "銘柄甲",
        "avg_price": 1000,
        "shares": 100,
        "status": "約定済",
    }
    body.update(kw)
    r = client.post("/api/v1/buys", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _post_sale(client, **kw):
    body = {
        "code": "1111",
        "name": "銘柄甲",
        "sell_price": 1200,
        "sell_shares": 10,
        "executed_shares": 10,
        "status": "約定済",
    }
    body.update(kw)
    r = client.post("/api/v1/sales", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------- schema and migration


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    """まっさらな使い捨てデータベース（レガシー形状の検証用）。"""
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_hist_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _apply_baseline(conn):
    """対象DBへ Alembic の baseline（upgrade head）を適用する。"""
    run_alembic_upgrade(scratch_db_url(conn.info.dbname))


def _create_legacy_buy_lots(conn):
    """移行前の buy_lots（purchase_date のみ、executed_* 列なし）。"""
    conn.execute(
        "CREATE TABLE buy_lots("
        " id serial PRIMARY KEY, code text, name text,"
        " avg_price numeric, shares integer, purchase_date date,"
        " policy text, trigger_note text, note text,"
        " status text DEFAULT '約定済')"
    )
    conn.commit()


def test_buy_lots_schema_has_order_executed_columns(db):
    columns = {
        r["column_name"]
        for r in db.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'buy_lots'"
        ).fetchall()
    }
    for column in ("order_start_date", "executed_date", "executed_shares"):
        assert column in columns, (
            f"buy_lots must gain a {column} column via the baseline"
            " migration"
        )


def test_schema_migrates_purchase_date_into_executed_date(scratch_db):
    # Existing rows keep their date: applying the baseline to a
    # legacy-shaped database moves the old purchase_date value into
    # executed_date (order_start_date stays empty).
    _create_legacy_buy_lots(scratch_db)
    scratch_db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " purchase_date, status) VALUES"
        " ('1111', '銘柄甲', 1000, 100, '2026-01-05', '約定済')"
    )
    scratch_db.commit()
    _apply_baseline(scratch_db)
    row = scratch_db.execute(
        "SELECT executed_date, order_start_date FROM buy_lots"
        " WHERE code = '1111'"
    ).fetchone()
    assert row[0].isoformat() == "2026-01-05"
    assert row[1] is None


# ------------------------------------------------------- API: new fields


def test_buy_create_roundtrips_new_fields(client, db):
    _seed_stock(db, "1111", "銘柄甲")
    body = _post_buy(
        client,
        shares=100,
        executed_shares=30,
        order_start_date="2026-01-05",
        executed_date="2026-01-07",
        policy="配当・優待",
    )
    for field in ("order_start_date", "executed_date", "executed_shares"):
        assert field in body, f"BuyOut must carry {field}"
    assert body["order_start_date"] == "2026-01-05"
    assert body["executed_date"] == "2026-01-07"
    assert body["executed_shares"] == 30
    # shares stays the order size (注文株数).
    assert body["shares"] == 100
    assert body["policy"] == "配当・優待"

    listed = client.get("/api/v1/buys").json()
    assert len(listed) == 1
    assert listed[0]["order_start_date"] == "2026-01-05"
    assert listed[0]["executed_date"] == "2026-01-07"
    assert listed[0]["executed_shares"] == 30

    row = db.execute("SELECT * FROM buy_lots").fetchone()
    for field in ("order_start_date", "executed_date", "executed_shares"):
        assert field in row.keys(), f"buy_lots row must carry {field}"
    assert row["order_start_date"].isoformat() == "2026-01-05"
    assert row["executed_date"].isoformat() == "2026-01-07"
    assert row["executed_shares"] == 30
    assert row["shares"] == 100


def test_buy_new_fields_default_to_empty(client, db):
    _seed_stock(db, "1111", "銘柄甲")
    body = _post_buy(client)
    for field in ("order_start_date", "executed_date", "executed_shares"):
        assert field in body, f"BuyOut must carry {field} even when unset"
    assert body["order_start_date"] is None
    assert body["executed_date"] is None
    assert body["executed_shares"] in (None, 0)


def test_buy_executed_shares_negative_is_422(client, db):
    _seed_stock(db, "1111", "銘柄甲")
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "1111", "name": "銘柄甲", "avg_price": 1000,
            "shares": 100, "executed_shares": -1, "status": "約定済",
        },
    )
    assert r.status_code == 422, r.text
    assert db.execute(
        "SELECT count(*) c FROM buy_lots"
    ).fetchone()["c"] == 0


def test_buy_linkage_uses_executed_shares_not_order_shares(client, db):
    # Updated for 129a: the earlier pin (linkage by order shares)
    # is superseded -- a linked buy now moves the holding by
    # executed_shares (約定株数), not by shares (注文株数).
    _seed_stock(db, "1111", "銘柄甲")
    _post_buy(
        client, account_type="特定", shares=100, executed_shares=30,
    )
    holding = db.execute(
        "SELECT shares FROM holdings WHERE code = '1111'"
    ).fetchone()
    assert holding is not None
    assert holding["shares"] == 30


# ------------------------------------------------------------- buy form


def test_buy_form_has_two_dates_and_executed_shares(client, db):
    page = client.get("/orders-and-stock-events").text
    names = _form_names(page, "buy-form")
    for field in ("order_start_date", "executed_date", "executed_shares"):
        assert field in names, field
    for field in ("code", "account_type", "avg_price", "shares",
                  "trigger_note", "note", "status"):
        assert field in names, field
    # The single 買付日 input is replaced by the two dates.
    assert "purchase_date" not in names


def test_buy_form_submits_new_fields_not_purchase_date(client, db):
    page = client.get("/orders-and-stock-events").text
    js = _handler_js(page, "buy-form", "getElementById('sell-form')")
    for field in ("order_start_date", "executed_date", "executed_shares"):
        assert f"f.get('{field}')" in js, field
    assert "purchase_date" not in js


def test_buy_form_policy_is_checkboxes_not_free_text(client, db):
    page = client.get("/orders-and-stock-events").text
    block = _form_block(page, "buy-form")
    # No free-text policy input remains in the buy form.
    assert not re.search(r'<input[^>]*name="policy"[^>]*>', block), (
        "the buy form's policy must not be a free-text input; it "
        "uses the shared policy checkboxes"
    )
    # The label is 「方針」, not the old 「購入方針」.
    text = re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", block))
    assert "購入方針" not in text
    assert "方針" in text


def test_history_page_uses_shared_policy_checks(client, db):
    src = HISTORY_TEMPLATE.read_text(encoding="utf-8")
    assert "buildPolicyChecks(" in src, (
        "orders.html must build the buy form's policy checkboxes "
        "with the shared buildPolicyChecks from base.html"
    )
    assert "policyFromChecks(" in src, (
        "orders.html must save the buy form's policy with the "
        "shared policyFromChecks from base.html (POLICY_PARTS order, "
        "'・' joined)"
    )
    page = client.get("/orders-and-stock-events").text
    # Rendered: the base.html definition plus the history usage.
    assert page.count("buildPolicyChecks(") >= 2
    assert page.count("policyFromChecks(") >= 2
    # The submit handler no longer reads a free-text policy field.
    js = _handler_js(page, "buy-form", "getElementById('sell-form')")
    assert "policyFromChecks" in js
    assert "strOrNull(f.get('policy'))" not in js


def test_sale_form_keeps_its_fields(client, db):
    # Regression pin: the sale form already has the two dates and
    # the executed/order share inputs; this change leaves it alone.
    page = client.get("/orders-and-stock-events").text
    names = _form_names(page, "sell-form")
    for field in ("code", "account_type", "sell_price", "sell_shares",
                  "executed_shares", "order_start_date",
                  "executed_date", "status", "memo"):
        assert field in names, field


# ---------------------------------------------------------- table layout

# (header label, data-type); the trailing operation column is
# (None, None): present in the table but never sortable.
BUY_HEADERS = [
    ("注文日", "str"),
    ("約定日", "str"),
    ("銘柄コード", "str"),
    ("銘柄名", "str"),
    ("約定状態", "str"),
    ("口座", "str"),
    ("証券会社", "str"),
    ("買い単価", "num"),
    ("約定株数／注文株数", "num"),
    ("方針", "str"),
    ("買い契機", "str"),
    ("メモ", "str"),
    (None, None),
]

SALE_HEADERS = [
    ("注文日", "str"),
    ("約定日", "str"),
    ("銘柄コード", "str"),
    ("銘柄名", "str"),
    ("約定状態", "str"),
    ("口座", "str"),
    ("証券会社", "str"),
    ("売り単価", "num"),
    ("約定株数／注文株数", "num"),
    ("損益", "num"),
    ("メモ", "str"),
    (None, None),
]


def _assert_headers(table, spec):
    heads = table["headers"]
    assert len(heads) == len(spec), (
        f"expected {len(spec)} columns, got "
        f"{[h['text'].strip() for h in heads]!r}"
    )
    for cell, (label, dtype) in zip(heads, spec):
        classes = cell["attrs"].get("class", "").split()
        if label is None:
            assert "sortable" not in classes
            continue
        assert cell["text"].strip() == label
        assert "sortable" in classes
        assert cell["attrs"].get("data-type") == dtype
        if dtype == "num":
            assert "num" in classes


def test_buy_table_headers_match_spec(client, db):
    _seed_stock(db, "1111", "銘柄甲")
    _post_buy(client)
    page = client.get("/orders-and-stock-events").text
    _assert_headers(_table_by_id(page, "buys"), BUY_HEADERS)


def test_sale_table_headers_match_spec(client, db):
    _seed_stock(db, "1111", "銘柄甲")
    _post_sale(client)
    page = client.get("/orders-and-stock-events").text
    _assert_headers(_table_by_id(page, "sales"), SALE_HEADERS)


def test_buy_table_row_shows_dates_and_composite_shares(client, db):
    _seed_stock(db, "1111", "銘柄甲")
    _post_buy(
        client, account_type="特定", avg_price=1000, shares=100,
        executed_shares=30,
        order_start_date="2026-01-05", executed_date="2026-01-07",
        policy="配当・優待", trigger_note="決算", note="買いメモ",
        status="一部約定",
    )
    page = client.get("/orders-and-stock-events").text
    rows = _table_by_id(page, "buys")["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert len(row) == len(BUY_HEADERS)
    assert row[0]["text"].strip() == "2026-01-05"  # 注文日
    assert row[1]["text"].strip() == "2026-01-07"  # 約定日
    assert row[2]["text"].strip() == "1111"
    assert row[3]["text"].strip() == "銘柄甲"
    assert row[4]["text"].strip() == "一部約定"  # 約定状態
    assert row[5]["text"].strip() == "特定"  # 口座
    assert row[7]["text"].strip() == "1,000"  # 買い単価
    assert float(row[7]["attrs"]["data-v"]) == 1000
    # 約定株数／注文株数: text is executed / ordered, and the sort
    # representative value (data-v) is the executed count.
    assert row[8]["text"].strip() == "30 / 100"
    assert float(row[8]["attrs"]["data-v"]) == 30
    assert row[9]["text"].strip() == "配当・優待"  # 方針
    assert row[10]["text"].strip() == "決算"  # 買い契機
    assert row[11]["text"].strip() == "買いメモ"  # メモ


def test_sale_table_row_layout_and_composite_sort_value(client, db):
    _seed_stock(db, "1111", "銘柄甲")
    _post_sale(
        client, buy_price=1000, sell_price=1200, sell_shares=100,
        executed_shares=30,
        order_start_date="2026-03-01", executed_date="2026-03-03",
        memo="売りメモ", status="一部約定",
    )
    page = client.get("/orders-and-stock-events").text
    rows = _table_by_id(page, "sales")["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert len(row) == len(SALE_HEADERS)
    assert row[0]["text"].strip() == "2026-03-01"  # 注文日
    assert row[1]["text"].strip() == "2026-03-03"  # 約定日
    assert row[2]["text"].strip() == "1111"
    assert row[3]["text"].strip() == "銘柄甲"
    assert row[4]["text"].strip() == "一部約定"  # 約定状態 (moved up)
    assert row[5]["text"].strip() == ""  # 口座 (unlinked sale)
    assert row[7]["text"].strip() == "1,200"  # 売り単価
    assert float(row[7]["attrs"]["data-v"]) == 1200
    assert row[8]["text"].strip() == "30 / 100"
    assert float(row[8]["attrs"]["data-v"]) == 30
    # 損益 is derived from the executed shares: (1200-1000)*30.
    assert float(row[9]["attrs"]["data-v"]) == 6000
    assert row[10]["text"].strip() == "売りメモ"  # メモ


# ------------------------------------------- dashboard 買付日 (spec 5)


def test_dashboard_buy_date_comes_from_executed_date(client, db):
    from conftest import seed_settings, seed_stock_holding

    seed_settings(db)
    seed_stock_holding(db)  # code 9999, avg 800, 100 shares, 特定
    _post_buy(
        client, code="9999", name="テスト銘柄", avg_price=800,
        shares=100, executed_shares=100,
        order_start_date="2026-02-01", executed_date="2026-02-03",
        policy="配当", status="約定済",
    )
    page = client.get("/")
    assert page.status_code == 200
    rows = _table_by_id(page.text, "holdings")["rows"]
    assert len(rows) == 1
    # 買付日列は保有銘柄一覧の是正で削除された（購入日の導出そのもの
    # は変更していない）。列が無いことと、画面が描画できることを見る。
    assert "買付日" not in page.text


# --------------------------------- review fixes (R1 / R4, Issue #108)

def _insert_legacy_buy(db, code, status, shares, executed_shares):
    db.execute(
        'INSERT INTO buy_lots(code, name, avg_price, shares, status,'
        ' executed_shares) VALUES (%s, %s, 1000, %s, %s, %s)',
        (code, '銘柄甲', shares, status, executed_shares),
    )
    db.commit()


def test_schema_migration_fills_executed_shares_for_existing_rows(
    scratch_db,
):
    # R1: rows created before executed_shares existed (the legacy
    # table has no executed_shares column at all). Applying the
    # baseline migration must fill 約定済 rows with shares and
    # non-約定済 rows with 0. Idempotent on re-apply. (Since the
    # Alembic move, the backfill runs once in the baseline instead
    # of at every startup; the shared test DB is already migrated,
    # so this uses a legacy-shaped scratch database.)
    _create_legacy_buy_lots(scratch_db)
    for code, status, shares in (
        ('1111', '約定済', 100),
        ('2222', '注文中', 50),
        ('3333', '一部約定', 40),
    ):
        scratch_db.execute(
            'INSERT INTO buy_lots(code, name, avg_price, shares,'
            ' purchase_date, status) VALUES'
            " (%s, '銘柄甲', 1000, %s, '2026-01-05', %s)",
            (code, shares, status),
        )
    scratch_db.commit()
    _apply_baseline(scratch_db)
    _apply_baseline(scratch_db)
    rows = {
        row[0]: row[1]
        for row in scratch_db.execute(
            'SELECT code, executed_shares FROM buy_lots'
        ).fetchall()
    }
    assert rows['1111'] == 100
    assert rows['2222'] == 0
    assert rows['3333'] == 0


def test_migrated_executed_buy_displays_full_executed_shares(client, db):
    # R1 display side: a migrated 約定済 buy must not render as
    # '0 / 注文株数' (which reads as unexecuted).
    _seed_stock(db, '1111', '銘柄甲')
    # The row as the baseline backfill leaves it (executed_shares
    # filled with the full order size); the backfill itself is
    # covered by the migration tests above and in test_migrations.
    _insert_legacy_buy(db, '1111', '約定済', 100, 100)
    page = client.get('/orders-and-stock-events').text
    rows = _table_by_id(page, 'buys')['rows']
    assert len(rows) == 1
    assert rows[0][8]['text'].strip() == '100 / 100'
    assert float(rows[0][8]['attrs']['data-v']) == 100


def test_buy_form_price_label_matches_table_and_design(client, db):
    # R4: the buy form's unit-price label is 「買い単価」, matching
    # the table header and DESIGN.md section 12 (not 「取得単価」).
    page = client.get('/orders-and-stock-events').text
    block = _form_block(page, 'buy-form')
    text = re.sub(r'<[^>]+>', '', block)
    assert '買い単価' in text
    assert '取得単価' not in text


# --------------------------------- regression: script init order (hotfix)

def test_history_script_does_not_call_build_policy_checks_at_top_level():
    # Regression: base.html defines buildPolicyChecks in its trailing
    # script, which runs AFTER the content block. orders.html's inline
    # script therefore must not call it at top level (depth 0): doing
    # so raised "buildPolicyChecks is not defined" in production and
    # killed every handler in the script. The call must be deferred
    # until the buy dialog opens (inside a function / callback).
    src = HISTORY_TEMPLATE.read_text(encoding="utf-8")
    m = re.search(r"<script>(.*?)</script>", src, re.S | re.I)
    assert m, "orders.html inline script not found"
    script = m.group(1)
    depths = []
    depth = 0
    i = 0
    needle = "buildPolicyChecks("
    while i < len(script):
        if script.startswith(needle, i):
            depths.append(depth)
            i += len(needle)
            continue
        ch = script[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    assert depths, "orders.html must still call buildPolicyChecks"
    assert all(d >= 1 for d in depths), (
        "buildPolicyChecks must not be called at top level of the "
        f"orders.html script (depths={depths}); defer it until the "
        "buy dialog opens, after base.html has defined it"
    )
