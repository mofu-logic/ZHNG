"""Holdings CSV import (Issue #131, split PR 131a: service/API layer):
POST /api/v1/holdings/import reworked as baseline placement.

Domain rules under test (spec: lifecycle spec section 3.5 and
Issue #131; this file defines the 131a API contract):

- The endpoint takes multipart form data: the CSV `file`, one
  mapping field per item (`code_col`, `account_type_col`,
  `avg_price_col`, `shares_col`) whose value is either a header
  name or a 1-based column number, the required `broker`, and the
  optional as-of fields below. `code_col` is required; the other
  mappings are optional. When any mapping names a header, the
  first row is the header row; column numbers work with or
  without one, and the two styles may be mixed per item.
- The old `mode` parameter (overwrite / skip / add) is abolished:
  sending it changes nothing. Every applicable row is applied as
  a baseline placement on its key, never as an addition or a
  skip.
- `broker` is required and must be a name registered in the
  brokers master; a missing or unregistered broker is a 422 and
  nothing is imported. For an unregistered broker the detail
  guides the user to register the broker on the settings page.
- `as_of_kind` is one of "prev_business_day" (the default),
  "today" or "date". With "date", `as_of_date` (YYYY-MM-DD) is
  required; a future `as_of_date` is a 422, as is an unknown
  `as_of_kind`. The baseline event's date is: for
  "prev_business_day", the day reached by stepping back from
  today (JST) over weekends only (the existing _prev_trading_date
  convention; exchange holidays are not considered); for
  "today", today (JST); for "date", the given date.
- Each CSV row places a baseline event on the key
  (code, account_type, broker): kind "baseline", source_type
  "import", event_date as above, abs_shares / abs_avg_price from
  the row, and the key is re-derived. A key that already has a
  holding is replaced by the row's absolute values (never
  merged). Keys absent from the CSV and keys of other brokers
  are never touched.
- Before the baseline is placed on a key that only carries
  legacy (old-model) events, the key is converted to the new
  model (the same handling as _place_baseline_on_key).
- A not_in_baseline delta dated on or before the baseline's
  date is treated as included in the baseline: its mark is
  cleared (relative to the baseline date, not to today). A
  marked delta dated after the baseline date keeps its mark.
- The file is decoded as UTF-8 or Shift_JIS (auto-detected).
  Numbers may carry comma separators ("1,000"). Blank lines are
  ignored. A row's number in the result is its 1-based line
  number in the file (the header row is row 1).
- Rows are processed in order, each on its own: one bad row
  never stops the rest, and rows that succeeded stay imported.
  A row fails when its code is empty or a numeric value cannot
  be parsed. A code the stock master does not know is resolved
  first from the accumulated master data (existing stocks ->
  J-Quants master -> quotation master, the same stock
  resolution as manual registration); when the resolution
  fails the row fails and nothing is registered for it.
- Without an account mapping -- or with an empty account cell --
  the account defaults to "特定".
- Shares and average price are both required to place a
  baseline: without a shares mapping, or without an average
  price mapping, every (otherwise applicable) row fails.
- The answer is 200 with the summary
  {"baselines", "failed", "failures", "discrepancies"}:
  "baselines" is the number of baselines placed, "failures"
  lists {"row", "reason"} per failed row ("failed" is its
  length), and "discrepancies" lists, for each applied row
  whose pre-import derived share count differs from the CSV
  share count, {"code", "account_type", "before_shares",
  "csv_shares"}. The old added / updated / skipped counts are
  gone from the response.
- File-level problems answer 422 and import nothing: the file
  cannot be decoded as UTF-8 or Shift_JIS, the code mapping
  does not resolve (unknown header name, column number out of
  range), or the file / code mapping is missing.
"""
import datetime

from conftest import seed_stock_holding
from test_fetch import make_fake_client
from test_holdings_crud import _named_fake_client

from app import main
from app.config import JST

HEADER = "コード,口座,平均取得単価,株数,貸株数,発注数,保管区分"
FULL_MAPPING = {
    "code_col": "コード",
    "account_type_col": "口座",
    "avg_price_col": "平均取得単価",
    "shares_col": "株数",
}
NUMBER_MAPPING = {
    "code_col": "1",
    "account_type_col": "2",
    "avg_price_col": "3",
    "shares_col": "4",
}
BROKER = "テスト証券"
OTHER_BROKER = "他社証券"
TODAY = datetime.datetime.now(JST).date()


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


def _prev_business_day(on):
    """The previous business day by the existing convention:
    step back from `on` over weekends only."""
    cur = on - datetime.timedelta(days=1)
    while cur.weekday() >= 5:
        cur -= datetime.timedelta(days=1)
    return cur


def _csv(rows, header=HEADER):
    lines = [header] if header is not None else []
    lines += rows
    return ("\n".join(lines) + "\n").encode("utf-8")


def _import(client, data_bytes, mapping=None, broker=BROKER, **fields):
    data = dict(mapping or {})
    if broker is not None:
        data["broker"] = broker
    data.update(fields)
    return client.post(
        "/api/v1/holdings/import",
        files={"file": ("holdings.csv", data_bytes, "text/csv")},
        data=data,
    )


def _seed_broker(db, name=BROKER):
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s) ON CONFLICT DO NOTHING",
        (name,),
    )
    db.commit()


def _seed_stock(db, code="9999", name="テスト銘柄"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        (code, name),
    )
    db.commit()


def _seed_holding(db, code="9999", account_type="特定", avg_price=800,
                  shares=100, broker=BROKER):
    _seed_stock(db, code)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, %s, %s, %s, %s)",
        (code, account_type, broker, avg_price, shares),
    )
    db.commit()


def _holding(db, code="9999", account_type="特定", broker=BROKER):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id",
        (code,),
    ).fetchall()


def _baselines(db, code="9999"):
    return [e for e in _events(db, code) if e["kind"] == "baseline"]


def _all_events(db):
    return db.execute(
        "SELECT * FROM holding_events ORDER BY id"
    ).fetchall()


def _count(db, table):
    return db.execute(
        f"SELECT count(*) c FROM {table}"
    ).fetchone()["c"]


def _assert_baseline(event, *, shares, avg_price, on, broker=BROKER,
                     account_type="特定"):
    assert event["kind"] == "baseline"
    assert event["source_type"] == "import"
    assert event["broker"] == broker
    assert event["account_type"] == account_type
    assert event["event_date"] == on
    assert event["abs_shares"] == shares
    if shares == 0:
        assert event["abs_avg_price"] is None
    else:
        assert float(event["abs_avg_price"]) == float(avg_price)


# ---------------------------------------------------------------- openapi


def test_import_openapi_path(client, db):
    doc = client.get("/openapi.json").json()
    assert "/api/v1/holdings/import" in doc["paths"]
    assert "post" in doc["paths"]["/api/v1/holdings/import"]


# ---------------------------------------------------------------- basics


def test_import_utf8_by_header_names(client, db):
    _seed_broker(db)
    _seed_stock(db, "9999")
    _seed_stock(db, "1111", "別銘柄")
    data = _csv([
        "9999,特定,800,100,10,2,保護",
        "1111,NISA,1500,200,0,0,",
    ])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 2
    assert body["failed"] == 0
    assert body["failures"] == []
    h = _holding(db)
    assert h["shares"] == 100
    assert float(h["avg_price"]) == 800.0
    h2 = _holding(db, "1111", "NISA")
    assert h2["shares"] == 200
    assert float(h2["avg_price"]) == 1500.0
    # Each row placed exactly one baseline event, dated the
    # previous business day by default.
    events = _events(db)
    assert len(events) == 1
    _assert_baseline(events[0], shares=100, avg_price=800,
                     on=_prev_business_day(TODAY))
    events2 = _events(db, "1111")
    assert len(events2) == 1
    _assert_baseline(events2[0], shares=200, avg_price=1500,
                     on=_prev_business_day(TODAY), account_type="NISA")


def test_import_shift_jis_by_header_names(client, db):
    _seed_broker(db)
    _seed_stock(db)
    text = HEADER + "\n9999,特定,800,100,0,0,\n"
    r = _import(client, text.encode("cp932"), FULL_MAPPING)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)
    assert h["shares"] == 100
    assert float(h["avg_price"]) == 800.0


def test_import_by_column_numbers(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,10,2,保護"], header=None)
    r = _import(client, data, NUMBER_MAPPING)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)
    assert h["shares"] == 100
    assert float(h["avg_price"]) == 800.0


def test_import_mixed_header_and_number_mapping(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,800,100"], header="コード,単価,株数")
    mapping = {"code_col": "1", "avg_price_col": "単価", "shares_col": "株数"}
    r = _import(client, data, mapping)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)
    assert h["shares"] == 100
    assert float(h["avg_price"]) == 800.0


def test_import_minimal_mapping_defaults(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,800,100"], header=None)
    mapping = {"code_col": "1", "avg_price_col": "2", "shares_col": "3"}
    r = _import(client, data, mapping)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)  # no account mapping: 特定 by default
    assert h is not None
    assert h["shares"] == 100


def test_import_empty_account_cell_defaults_to_tokutei(client, db):
    _seed_broker(db)
    _seed_stock(db, "9999")
    _seed_stock(db, "1111", "別銘柄")
    data = _csv([
        "9999,NISA,800,100,0,0,",
        "1111,,600,50,0,0,",
    ])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 2
    assert _holding(db, "9999", "NISA") is not None
    assert _holding(db, "1111", "特定") is not None


def test_import_comma_separated_numbers(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(['9999,特定,"1,234.5","1,000",0,0,'])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)
    assert h["shares"] == 1000
    assert float(h["avg_price"]) == 1234.5


def test_import_code_cell_is_stripped(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv([" 9999 ,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    assert _holding(db) is not None


# ------------------------------------------------------- baseline semantics


def test_import_replaces_existing_holding_with_absolute_values(client, db):
    # A key that already has a holding gets a baseline with the
    # row's absolute values: no merging, no weighted average.
    _seed_broker(db)
    _seed_holding(db)  # 9999 特定 テスト証券: 100 @ 800
    data = _csv(["9999,特定,950,300,0,0,"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)
    assert h["shares"] == 300
    assert float(h["avg_price"]) == 950.0
    baselines = _baselines(db)
    assert len(baselines) == 1
    _assert_baseline(baselines[0], shares=300, avg_price=950,
                     on=_prev_business_day(TODAY))


def test_import_mode_field_no_longer_changes_anything(client, db):
    # The mode parameter is abolished: mode="skip" does not skip
    # an existing holding and mode="add" does not add to it.
    _seed_broker(db)
    _seed_holding(db)  # 100 @ 800
    data = _csv(["9999,特定,950,300,0,0,"])
    r = _import(client, data, FULL_MAPPING, mode="skip")
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)
    assert h["shares"] == 300
    assert float(h["avg_price"]) == 950.0

    data = _csv(["9999,特定,1000,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, mode="add")
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)
    assert h["shares"] == 100  # replaced, not 300 + 100
    assert float(h["avg_price"]) == 1000.0
    assert len(_baselines(db)) == 2


def test_import_leaves_other_brokers_and_absent_codes_untouched(client, db):
    _seed_broker(db)
    _seed_broker(db, OTHER_BROKER)
    _seed_holding(db, broker=OTHER_BROKER)  # 9999 特定 他社: 100 @ 800
    _seed_holding(db, code="1111", shares=50, avg_price=600,
                  broker=BROKER)  # not present in the CSV
    data = _csv(["9999,特定,950,300,0,0,"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    # The imported broker's key is the baseline value.
    assert _holding(db)["shares"] == 300
    # The other broker's key for the same code is untouched and
    # recorded no event.
    other = _holding(db, broker=OTHER_BROKER)
    assert other["shares"] == 100
    assert float(other["avg_price"]) == 800.0
    assert [e for e in _events(db) if e["broker"] == OTHER_BROKER] == []
    # A code absent from the CSV is untouched.
    absent = _holding(db, "1111")
    assert absent["shares"] == 50
    assert _events(db, "1111") == []


def test_import_zero_shares_row_places_zero_baseline(client, db):
    _seed_broker(db)
    _seed_holding(db)  # 100 @ 800
    data = _csv(["9999,特定,0,0,0,0,"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 1
    # A 0-share baseline means no holding remains for the key.
    assert _holding(db) is None
    baselines = _baselines(db)
    assert len(baselines) == 1
    _assert_baseline(baselines[0], shares=0, avg_price=0,
                     on=_prev_business_day(TODAY))
    # The disappearance is a discrepancy: 100 before, 0 in the CSV.
    assert len(body["discrepancies"]) == 1
    disc = body["discrepancies"][0]
    assert disc["code"] == "9999"
    assert disc["before_shares"] == 100
    assert disc["csv_shares"] == 0


def test_import_rows_apply_in_order_within_one_file(client, db):
    _seed_broker(db)
    _seed_holding(db, shares=80, avg_price=700)
    data = _csv([
        "9999,特定,800,100,0,0,",
        "9999,特定,1000,150,0,0,",
    ])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    # Both rows place a baseline; the later row wins.
    assert body["baselines"] == 2
    h = _holding(db)
    assert h["shares"] == 150
    assert float(h["avg_price"]) == 1000.0
    assert len(_baselines(db)) == 2
    # Each row's discrepancy is measured against the state just
    # before that row is applied.
    discs = [(x["code"], x["before_shares"], x["csv_shares"])
             for x in body["discrepancies"]]
    assert discs == [("9999", 80, 100), ("9999", 100, 150)]


# ---------------------------------------------------------------- broker


def test_import_missing_broker_is_422(client, db):
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, broker=None)
    assert r.status_code == 422
    assert _count(db, "holdings") == 0
    assert _all_events(db) == []


def test_import_unregistered_broker_is_422_with_settings_guidance(client, db):
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, broker="未登録証券")
    assert r.status_code == 422
    detail = r.json()["detail"]
    # The detail guides the user to register the broker on the
    # settings page (spec 3.5).
    assert "設定画面" in detail
    assert "証券会社" in detail
    assert "登録" in detail
    assert _count(db, "holdings") == 0
    assert _all_events(db) == []


# ---------------------------------------------------------------- as-of


def test_import_as_of_today_dates_baseline_today(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="today")
    assert r.status_code == 200, r.text
    baselines = _baselines(db)
    assert len(baselines) == 1
    _assert_baseline(baselines[0], shares=100, avg_price=800, on=TODAY)


def test_import_as_of_prev_business_day_explicit(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING,
                as_of_kind="prev_business_day")
    assert r.status_code == 200, r.text
    baselines = _baselines(db)
    assert len(baselines) == 1
    _assert_baseline(baselines[0], shares=100, avg_price=800,
                     on=_prev_business_day(TODAY))


def test_import_as_of_date_uses_given_date(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="date",
                as_of_date=d(-3).isoformat())
    assert r.status_code == 200, r.text
    baselines = _baselines(db)
    assert len(baselines) == 1
    _assert_baseline(baselines[0], shares=100, avg_price=800, on=d(-3))


def test_import_as_of_date_today_is_allowed(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="date",
                as_of_date=TODAY.isoformat())
    assert r.status_code == 200, r.text
    baselines = _baselines(db)
    assert len(baselines) == 1
    _assert_baseline(baselines[0], shares=100, avg_price=800, on=TODAY)


def test_import_as_of_date_without_date_is_422(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="date")
    assert r.status_code == 422
    assert _count(db, "holdings") == 0
    assert _all_events(db) == []


def test_import_as_of_future_date_is_422(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="date",
                as_of_date=d(1).isoformat())
    assert r.status_code == 422
    assert _count(db, "holdings") == 0
    assert _all_events(db) == []


def test_import_invalid_as_of_kind_is_422(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="yesterday")
    assert r.status_code == 422
    assert _count(db, "holdings") == 0
    assert _all_events(db) == []


# ------------------------------------------------------------- summary


def test_import_summary_shape_has_no_mode_counts(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 1
    assert body["failed"] == 0
    assert body["failures"] == []
    assert isinstance(body["discrepancies"], list)
    # The old mode-based counts are abolished.
    for key in ("added", "updated", "skipped"):
        assert key not in body, key


def test_import_discrepancies_report_differing_rows_only(client, db):
    _seed_broker(db)
    _seed_holding(db)  # 9999 特定: 100 @ 800
    _seed_holding(db, code="1111", shares=50, avg_price=600)
    _seed_stock(db, "2222", "銘柄丙")
    data = _csv([
        "9999,特定,950,300,0,0,",   # differs: 100 -> 300
        "1111,特定,600,50,0,0,",    # same share count: no discrepancy
        "2222,特定,500,abc,0,0,",   # failed row: no discrepancy
    ])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 2
    assert body["failed"] == 1
    assert len(body["discrepancies"]) == 1
    disc = body["discrepancies"][0]
    assert disc["code"] == "9999"
    assert disc["before_shares"] == 100
    assert disc["csv_shares"] == 300


# ------------------------------------------------- not_in_baseline marks


def _seed_baseline(db, *, on, shares=100, avg_price=800, broker=BROKER):
    row = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, abs_shares, abs_avg_price, event_date)"
        " VALUES ('9999','特定',%s,'baseline','manual',NULL,%s,%s,%s)"
        " RETURNING id",
        (broker, shares, avg_price, on),
    ).fetchone()
    db.commit()
    return row["id"]


def _seed_marked_buy(db, *, on, delta=30, price=1000, broker=BROKER):
    row = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, price, event_date,"
        " not_in_baseline)"
        " VALUES ('9999','特定',%s,'buy','buy_lot',NULL,%s,%s,%s,TRUE)"
        " RETURNING id",
        (broker, delta, price, on),
    ).fetchone()
    db.commit()
    return row["id"]


def test_import_baseline_clears_marks_on_or_before_baseline_date(client, db):
    # Marked deltas dated on or before the import baseline's date
    # are included in the baseline's actuals: their marks are
    # cleared (relative to the baseline date, not to today) and
    # they are not applied again after the baseline.
    _seed_broker(db)
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    early = _seed_marked_buy(db, on=d(-5), delta=30, price=1000)
    same_day = _seed_marked_buy(db, on=d(-2), delta=10, price=1000)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('9999','特定',%s,857.14,140)",
        (BROKER,),
    )
    db.commit()

    data = _csv(["9999,特定,900,200,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="date",
                as_of_date=d(-2).isoformat())
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    events = {e["id"]: e for e in _events(db)}
    assert not events[early]["not_in_baseline"]
    assert not events[same_day]["not_in_baseline"]
    # The holding is exactly the baseline's absolute values: the
    # marked deltas were not applied on top of it.
    h = _holding(db)
    assert h["shares"] == 200
    assert float(h["avg_price"]) == 900.0


def test_import_baseline_keeps_marks_after_baseline_date(client, db):
    # A marked delta dated after the import baseline's date is
    # not part of that baseline's actuals: it keeps its mark and
    # still applies after the baseline.
    _seed_broker(db)
    _seed_stock(db)
    _seed_baseline(db, on=d(-10), shares=100, avg_price=800)
    later = _seed_marked_buy(db, on=TODAY, delta=30, price=1000)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('9999','特定',%s,800,100)",
        (BROKER,),
    )
    db.commit()

    data = _csv(["9999,特定,900,200,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="date",
                as_of_date=d(-2).isoformat())
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    events = {e["id"]: e for e in _events(db)}
    assert events[later]["not_in_baseline"]
    # Baseline 200 @ 900, then the marked buy of 30 @ 1000 applies.
    h = _holding(db)
    assert h["shares"] == 230
    assert float(h["avg_price"]) == (200 * 900 + 30 * 1000) / 230


# ------------------------------------------------------- legacy conversion


def test_import_converts_legacy_only_key_before_placing_baseline(client, db):
    # A key whose events are only legacy (event_date NULL) is
    # converted to the new model first, then the baseline is
    # placed (the same handling as _place_baseline_on_key).
    _seed_broker(db)
    _seed_stock(db)
    lot = db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, broker, executed_shares, executed_date)"
        " VALUES ('9999','テスト銘柄',1000,100,'約定済','特定',%s,100,%s)"
        " RETURNING id",
        (BROKER, d(-20)),
    ).fetchone()
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, delta_shares, shares_before,"
        " shares_after, avg_price_before, avg_price_after)"
        " VALUES ('9999','特定',%s,'buy','buy_lot',%s,100,0,100,NULL,"
        "1000)",
        (BROKER, lot["id"]),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('9999','特定',%s,1000,100)",
        (BROKER,),
    )
    db.commit()
    assert all(e["event_date"] is None for e in _events(db))

    data = _csv(["9999,特定,900,150,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="today")
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    # No legacy (dateless) events remain on the key.
    assert all(e["event_date"] is not None for e in _events(db))
    baselines = _baselines(db)
    assert len(baselines) == 1
    _assert_baseline(baselines[0], shares=150, avg_price=900, on=TODAY)
    h = _holding(db)
    assert h["shares"] == 150
    assert float(h["avg_price"]) == 900.0


# ---------------------------------------------------------------- row failures


def test_import_row_failures_do_not_stop_other_rows(client, db):
    _seed_broker(db)
    _seed_stock(db, "1111", "銘柄甲")
    _seed_stock(db, "2222", "銘柄乙")
    data = _csv([
        "1111,特定,500,100,0,0,",   # row 2: ok
        ",特定,500,100,0,0,",        # row 3: empty code
        "2222,特定,500,abc,0,0,",   # row 4: shares not a number
        "2222,特定,600,50,0,0,",    # row 5: ok
    ])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 2
    assert body["failed"] == 2
    assert body["failed"] == len(body["failures"])
    assert [f["row"] for f in body["failures"]] == [3, 4]
    assert all(f["reason"] for f in body["failures"])
    assert _holding(db, "1111")["shares"] == 100
    assert _holding(db, "2222")["shares"] == 50
    assert len(_baselines(db, "1111")) == 1
    assert len(_baselines(db, "2222")) == 1


def test_import_unknown_code_fetches_stock(client, db, monkeypatch):
    _seed_broker(db)
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    data = _csv(["7777,特定,800,100,0,0,"])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    stock = db.execute(
        "SELECT name FROM stocks WHERE code = '7777'"
    ).fetchone()
    assert stock["name"] == "テスト候補(株)"
    assert _holding(db, "7777") is not None
    assert len(_baselines(db, "7777")) == 1


def test_import_unknown_code_fetch_failure_fails_only_that_row(
        client, db, monkeypatch):
    _seed_broker(db)
    monkeypatch.setattr(
        main.httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    _seed_stock(db)
    data = _csv([
        "0000,特定,800,100,0,0,",   # row 2: fetch fails
        "9999,特定,800,100,0,0,",   # row 3: ok
    ])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 1
    assert body["failed"] == 1
    assert body["failures"][0]["row"] == 2
    assert body["failures"][0]["reason"]
    assert _count(db, "stocks") == 1  # only the seeded 9999
    assert _holding(db, "0000") is None
    assert _holding(db) is not None


# ---------------------------------------------------------------- file errors


def test_import_unknown_header_name_is_422(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    mapping = dict(FULL_MAPPING, code_col="証券コード")
    r = _import(client, data, mapping)
    assert r.status_code == 422
    assert _count(db, "holdings") == 0
    assert _all_events(db) == []


def test_import_code_column_out_of_range_is_422(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,800,100"], header=None)
    mapping = {"code_col": "9", "avg_price_col": "2", "shares_col": "3"}
    r = _import(client, data, mapping)
    assert r.status_code == 422
    assert _count(db, "holdings") == 0
    assert _all_events(db) == []


def test_import_undecodable_file_is_422(client, db):
    _seed_broker(db)
    r = _import(client, b"\xff\xff\xff\xff\xff", FULL_MAPPING)
    assert r.status_code == 422
    assert _count(db, "holdings") == 0


def test_import_missing_code_mapping_is_422(client, db):
    _seed_broker(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    mapping = {
        k: v for k, v in FULL_MAPPING.items() if k != "code_col"
    }
    r = _import(client, data, mapping)
    assert r.status_code == 422
    assert _count(db, "holdings") == 0


def test_import_missing_file_is_422(client, db):
    _seed_broker(db)
    data = dict(FULL_MAPPING, broker=BROKER)
    r = client.post("/api/v1/holdings/import", data=data)
    assert r.status_code == 422
    assert _count(db, "holdings") == 0


def test_import_truly_undecodable_file_is_422(client, db):
    # A truncated Shift_JIS lead byte decodes as neither UTF-8 nor
    # cp932. (0xFF alone would slip through cp932 as a private-use
    # character and only fail later, at header resolution.)
    _seed_broker(db)
    r = _import(client, b"\x82\x20\x82", FULL_MAPPING)
    assert r.status_code == 422
    assert _count(db, "holdings") == 0


def test_import_blank_code_mapping_is_422(client, db):
    # A whitespace-only code_col is a present-but-empty mapping:
    # stripped away, it leaves the required code mapping missing.
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,特定,800,100,0,0,"])
    mapping = dict(FULL_MAPPING, code_col=" ")
    r = _import(client, data, mapping)
    assert r.status_code == 422
    assert _count(db, "holdings") == 0


def test_import_header_only_file_imports_nothing(client, db):
    _seed_broker(db)
    r = _import(client, _csv([]), FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 0
    assert body["failed"] == 0
    assert body["failures"] == []
    assert body["discrepancies"] == []


# ------------------------------------------------- unmapped core columns
# A baseline carries an absolute share count and an absolute
# average price, so both mappings are required for every row:
# without either one, the row fails and nothing is placed.


def test_import_without_shares_mapping_fails_every_row(client, db):
    _seed_broker(db)
    _seed_stock(db)
    data = _csv(["9999,800"], header=None)
    mapping = {"code_col": "1", "avg_price_col": "2"}
    r = _import(client, data, mapping)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 0
    assert body["failed"] == 1
    assert body["failures"][0]["row"] == 1
    assert body["failures"][0]["reason"]
    assert _count(db, "holdings") == 0
    assert _all_events(db) == []


def test_import_without_avg_price_mapping_fails_every_row(client, db):
    _seed_broker(db)
    _seed_holding(db)  # 9999 特定: 100 @ 800
    _seed_stock(db, "1111", "別銘柄")
    data = _csv([
        "9999,200",
        "1111,50",
    ], header=None)
    mapping = {"code_col": "1", "shares_col": "2"}
    r = _import(client, data, mapping)
    assert r.status_code == 200, r.text
    body = r.json()
    # Neither the existing key nor the new code can be baselined
    # without an average price: both rows fail, nothing changes.
    assert body["baselines"] == 0
    assert body["failed"] == 2
    assert [f["row"] for f in body["failures"]] == [1, 2]
    h = _holding(db)
    assert h["shares"] == 100
    assert float(h["avg_price"]) == 800.0
    assert _holding(db, "1111") is None
    assert _all_events(db) == []


def test_import_row_value_edge_cases(client, db):
    _seed_broker(db)
    _seed_stock(db, "1111", "銘柄甲")
    _seed_stock(db, "2222", "銘柄乙")
    _seed_stock(db, "3333", "銘柄丙")
    data = _csv([
        "1111,特定,abc,100,0,0,",    # row 2: price not a number
        "2222,特定,500,-5,0,0,",     # row 3: negative shares
        "3333,特定,500,100,,,",      # row 4: blank trailing cells
        "1111,特定,-100,100,0,0,",   # row 5: negative price
        "2222,特定,NaN,100,0,0,",    # row 6: non-finite price
    ])
    r = _import(client, data, FULL_MAPPING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baselines"] == 1
    assert body["failed"] == 4
    assert [f["row"] for f in body["failures"]] == [2, 3, 5, 6]
    assert all(f["reason"] for f in body["failures"])
    # Row 4's blank trailing cells belong to unmapped columns
    # and do not stop the row from importing.
    h = _holding(db, "3333")
    assert h["shares"] == 100
    assert _holding(db, "1111") is None
    assert _holding(db, "2222") is None


# ------------------------------------------------- stacking with trades
# Cancelling is mark-only for new-model trades (130a), so an
# import baseline placed over a buy does not block its cancel,
# and because nothing is rolled back (and the baseline absorbs
# the buy in the derivation) the holding keeps its imported
# state.


def _buy_linked(client, **over):
    payload = {
        "code": "9999",
        "name": "テスト銘柄",
        "avg_price": 1000,
        "shares": 100,
        "executed_shares": 100,
        "executed_date": d(-20).isoformat(),
        "status": "約定済",
        "account_type": "特定",
        "broker": BROKER,
    }
    payload.update(over)
    return client.post("/api/v1/buys", json=payload)


def test_import_baseline_over_new_model_buy_then_cancel_marks_only(
        client, db):
    _seed_broker(db)
    _seed_stock(db)
    # 一部約定（注文200株・約定100株）で組む: 完全約定した注文の
    # 取消は仕様 §3.7 でできないため、取消できる買いは一部約定に限る。
    buy = _buy_linked(client, shares=200, executed_shares=100,
                      status="一部約定")
    assert buy.status_code in (200, 201), buy.text
    buy_id = buy.json()["id"]
    assert _holding(db)["shares"] == 100

    data = _csv(["9999,特定,1200,150,0,0,"])
    r = _import(client, data, FULL_MAPPING, as_of_kind="today")
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    h = _holding(db)
    assert h["shares"] == 150
    assert float(h["avg_price"]) == 1200.0

    # The buy is new-model, so its cancel is mark-only: the
    # baseline on top does not block it, and the imported state
    # stands (the baseline absorbs the voided buy either way).
    assert client.post(f"/api/v1/buys/{buy_id}/cancel").status_code == 200
    h = _holding(db)
    assert h["shares"] == 150
    assert float(h["avg_price"]) == 1200.0
    buys = {b["id"]: b for b in client.get("/api/v1/buys").json()}
    assert buys[buy_id]["cancelled_at"] is not None
    assert [e["kind"] for e in _events(db)] == ["buy", "baseline"]


# ---------------------------------------------------------------- page
# The dashboard modal follows the same contract as the API
# (review fix for PR #148): broker selection from the master,
# the as-of question, no mode selection, and a result display
# based on baselines / failures / discrepancies.


def test_dashboard_import_controls(client, db):
    seed_stock_holding(db)
    r = client.get("/")
    assert r.status_code == 200
    page = r.text
    assert "インポート" in page
    assert 'type="file"' in page
    assert 'name="file"' in page
    for field in ("code_col", "account_type_col", "avg_price_col",
                  "shares_col"):
        assert f'name="{field}"' in page, field
    assert "/api/v1/holdings/import" in page


def _import_modal(page):
    start = page.index('id="holding-import-dialog"')
    end = page.index("</script>", start)
    return page[start:end]


def test_dashboard_import_modal_has_no_mode_selection(client, db):
    seed_stock_holding(db)
    _seed_broker(db)
    page = client.get("/").text
    modal = _import_modal(page)
    assert 'name="mode"' not in modal
    assert "合算" not in modal


def test_dashboard_import_modal_broker_select_from_master(client, db):
    seed_stock_holding(db)
    _seed_broker(db)
    _seed_broker(db, OTHER_BROKER)
    page = client.get("/").text
    modal = _import_modal(page)
    assert 'name="broker"' in modal
    assert f'value="{BROKER}"' in modal
    assert f'value="{OTHER_BROKER}"' in modal
    # Brokers are registered, so the import can proceed and no
    # registration guidance is shown.
    assert "設定画面で証券会社を登録してください" not in modal
    assert 'id="holding-import-run" disabled' not in modal


def test_dashboard_import_modal_without_brokers_guides_to_settings(client, db):
    seed_stock_holding(db)
    page = client.get("/").text
    modal = _import_modal(page)
    assert "設定画面で証券会社を登録してください" in modal
    assert 'href="/settings"' in modal
    # The import cannot proceed while no broker is registered.
    assert 'id="holding-import-run" disabled' in modal


def test_dashboard_import_modal_as_of_question(client, db):
    seed_stock_holding(db)
    _seed_broker(db)
    page = client.get("/").text
    modal = _import_modal(page)
    # Heading and explanation follow docs/screens/holdings.md
    # (decided 2026-12-07): the wording refers to the CSV, not
    # to "this list".
    assert "このCSVデータはいつの時点のものですか" in modal
    assert (
        "このCSVがいつ時点のものかで、今日の売買の数え方が変わります。"
        "CSVを作った時点に合うものを選んでください"
    ) in modal
    assert 'name="as_of_kind"' in modal
    assert 'value="prev_business_day"' in modal
    assert 'value="today"' in modal
    assert 'value="date"' in modal
    # prev_business_day is the default choice.
    assert 'value="prev_business_day" checked' in modal
    assert "前営業日時点" in modal
    assert "当日時点" in modal
    assert "日付を指定" in modal
    # Each choice carries a note on what it means for today's trades,
    # with "一覧" aligned to "CSV" in the two choices that mention it.
    # The third choice ("日付を指定") has no such wording and is unchanged.
    assert "前営業日時点（今日の売買はCSVに含まれていないものとして別に数える）" in modal
    assert "当日時点（今日の売買はCSVに含まれているものとして扱う）" in modal
    assert "指定した日の終了時点の実績として扱う" in modal
    assert 'name="as_of_date"' in modal
    assert 'type="date"' in modal


def test_dashboard_import_modal_as_of_wording_has_no_old_list_wording(client, db):
    # The old wording must not remain anywhere in the as-of section:
    # neither the heading, the explanation, nor the choice labels.
    seed_stock_holding(db)
    _seed_broker(db)
    page = client.get("/").text
    modal = _import_modal(page)
    assert "この一覧はいつの時点のものですか" not in modal
    assert "いつの時点の実績かで今日の売買の扱いが変わるため確認します。" not in modal
    assert "今日の売買は一覧に含まれていない" not in modal
    assert "今日の売買は一覧に含まれている" not in modal


def test_dashboard_import_result_uses_new_summary_shape(client, db):
    seed_stock_holding(db)
    _seed_broker(db)
    page = client.get("/").text
    # The request carries broker / as_of fields (named form inputs
    # are picked up by FormData) and the result reads the new
    # response shape instead of the abolished mode counts.
    assert "s.baselines" in page
    assert "s.discrepancies" in page
    assert "s.added" not in page
    assert "s.updated" not in page
    assert "s.skipped" not in page
    assert "before_shares" in page
    assert "csv_shares" in page
