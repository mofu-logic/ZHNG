"""Issue #157（メンテナンス所見 S3）: ダッシュボードの「方針」「買付日」を
保有のキーと一致する買付ロットからだけ引き当てる。

仕様が定める契約を、実装に先立って失敗するテストで固定する。
対象はダッシュボード画面（GET /）の保有株一覧テーブル
（id="holdings"）の「方針」「買付日」列:

1. 同一銘柄を別口座区分で保有し、買付ロットが一方の口座にだけある
   場合、ロットの無い口座の行には他口座の方針・買付日が出ない。
2. 同一銘柄×同一口座を別証券会社で保有し、買付ロットが一方の
   証券会社にだけある場合、他方の行には出ない。証券会社が片方だけ
   NULL の場合も一致とはみなさない。
3. キーが一致する買付ロットがある場合は、従来どおり方針・買付日が
   出る。既存の優先順位（単価・株数が一致するロット優先、次に
   買付日＝約定日の新しい順）は壊さない。
4. 証券会社が双方 NULL（未指定）の場合は一致として引き当てる。

一致の判定は、銘柄コード × 口座区分 × 証券会社 のキー全体で行い、
NULL 同士は IS NOT DISTINCT FROM の意味で一致とする。

Red の確認（想定）: 現行のダッシュボードは buy_lots を銘柄コード
だけで引き当てている（web/app/main.py のサブクエリ2つ）ため、
1・2 のテストは「他口座・他社の方針／買付日が表示されてしまう」
理由で失敗する想定。3・4 のテストは現行でも通る回帰ピン。
セットアップ由来のエラー（DB 接続・スキーマ）では失敗しないこと。

注意: 方針は stock_judgments.policy があればそちらが優先される
（COALESCE、#114 で dividend_benefits から移行）ため、このテスト
では stock_judgments に方針を入れず、buy_lots 由来の引き当てだけ
を検証する。買付日は
buy_lots.executed_date（約定日）が表示される現行仕様に合わせ、
ロットの executed_date に日付を入れる。
"""
from html.parser import HTMLParser

from conftest import seed_settings

BROKER_A = "テスト証券"
BROKER_B = "他証券"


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


def _holdings_table(page):
    parser = _TableParser()
    parser.feed(page)
    for table in parser.tables:
        if table["id"] == "holdings":
            return table
    raise AssertionError("table id='holdings' not found")


def _header_index(table, label):
    labels = [h["text"].strip() for h in table["headers"]]
    assert label in labels, f"header {label!r} not in {labels}"
    return labels.index(label)


def _row_for(table, code, account_type, broker):
    code_idx = _header_index(table, "銘柄コード")
    account_idx = _header_index(table, "口座")
    broker_idx = _header_index(table, "証券会社")
    for row in table["rows"]:
        if (
            row[code_idx]["text"].strip() == code
            and row[account_idx]["text"].strip() == account_type
            and row[broker_idx]["text"].strip() == (broker or "")
        ):
            return row
    raise AssertionError(
        f"no holdings row for code={code!r} account={account_type!r} "
        f"broker={broker!r}"
    )


def _policy_and_date(table, row):
    policy = row[_header_index(table, "方針")]["text"].strip()
    purchase_date = row[_header_index(table, "買付日")]["text"].strip()
    return policy, purchase_date


def _seed_holding(db, code, account_type, broker, avg_price=800, shares=100):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT (code) DO NOTHING",
        (code, "テスト銘柄"),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price, shares)"
        " VALUES (%s, %s, %s, %s, %s)",
        (code, account_type, broker, avg_price, shares),
    )
    db.commit()


def _seed_buy_lot(
    db, code, account_type, broker, policy, executed_date,
    avg_price=800, shares=100,
):
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, policy,"
        " executed_date, account_type, broker, status)"
        " VALUES (%s, 'テスト銘柄', %s, %s, %s, %s, %s, %s, '約定済')",
        (code, avg_price, shares, policy, executed_date, account_type, broker),
    )
    db.commit()


def _dashboard(client, db):
    seed_settings(db)
    r = client.get("/")
    assert r.status_code == 200
    return _holdings_table(r.text)


# ---------------------------------------------------------- 1. 口座区分


def test_dashboard_policy_and_date_not_shown_for_other_account_type(
    client, db
):
    # Same stock in 特定 and NISA; the only buy lot belongs to NISA.
    _seed_holding(db, "9999", "特定", None)
    _seed_holding(db, "9999", "NISA", None)
    _seed_buy_lot(
        db, "9999", "NISA", None, "NISA口座の方針", "2026-02-03"
    )
    table = _dashboard(client, db)

    nisa_row = _row_for(table, "9999", "NISA", None)
    assert _policy_and_date(table, nisa_row) == ("NISA口座の方針", "2026-02-03")

    tokutei_row = _row_for(table, "9999", "特定", None)
    assert _policy_and_date(table, tokutei_row) == ("", ""), (
        "特定の行に NISA 口座の買付ロットの方針・買付日が出てはいけない"
    )


# ---------------------------------------------------------- 2. 証券会社


def test_dashboard_policy_and_date_not_shown_for_other_broker(client, db):
    # Same stock x account type at two brokers; the only buy lot
    # belongs to BROKER_A.
    _seed_holding(db, "8888", "特定", BROKER_A)
    _seed_holding(db, "8888", "特定", BROKER_B)
    _seed_buy_lot(
        db, "8888", "特定", BROKER_A, "テスト証券の方針", "2026-03-04"
    )
    table = _dashboard(client, db)

    a_row = _row_for(table, "8888", "特定", BROKER_A)
    assert _policy_and_date(table, a_row) == ("テスト証券の方針", "2026-03-04")

    b_row = _row_for(table, "8888", "特定", BROKER_B)
    assert _policy_and_date(table, b_row) == ("", ""), (
        "他証券の行にテスト証券の買付ロットの方針・買付日が出てはいけない"
    )


def test_dashboard_policy_and_date_not_shown_when_only_lot_broker_is_null(
    client, db
):
    # NULL on only one side is not a match (IS NOT DISTINCT FROM):
    # a lot with broker NULL must not be drawn onto a holding whose
    # broker is set.
    _seed_holding(db, "7777", "特定", BROKER_A)
    _seed_buy_lot(
        db, "7777", "特定", None, "証券会社未指定ロットの方針", "2026-04-05"
    )
    table = _dashboard(client, db)

    row = _row_for(table, "7777", "特定", BROKER_A)
    assert _policy_and_date(table, row) == ("", ""), (
        "証券会社が片方だけ NULL の買付ロットを一致とみなしてはいけない"
    )


# ------------------------------------------- 3. 一致ケース（回帰ピン）


def test_dashboard_policy_and_date_shown_when_key_matches(client, db):
    _seed_holding(db, "6666", "特定", BROKER_A)
    _seed_buy_lot(
        db, "6666", "特定", BROKER_A, "一致ロットの方針", "2026-05-06"
    )
    table = _dashboard(client, db)

    row = _row_for(table, "6666", "特定", BROKER_A)
    assert _policy_and_date(table, row) == ("一致ロットの方針", "2026-05-06")


def test_dashboard_policy_priority_preserved_within_matching_key(
    client, db
):
    # Existing priority inside the matching key: a lot whose
    # avg_price/shares match the holding wins over a newer lot, and
    # among matching lots the newest executed_date wins.
    _seed_holding(db, "5555", "特定", BROKER_A, avg_price=800, shares=100)
    _seed_buy_lot(
        db, "5555", "特定", BROKER_A, "古い一致ロット", "2026-01-15",
        avg_price=800, shares=100,
    )
    _seed_buy_lot(
        db, "5555", "特定", BROKER_A, "新しいが単価株数不一致", "2026-06-01",
        avg_price=900, shares=50,
    )
    _seed_buy_lot(
        db, "5555", "特定", BROKER_A, "新しい一致ロット", "2026-04-01",
        avg_price=800, shares=100,
    )
    table = _dashboard(client, db)

    row = _row_for(table, "5555", "特定", BROKER_A)
    assert _policy_and_date(table, row) == ("新しい一致ロット", "2026-04-01")


# ------------------------------------- 4. 証券会社が双方 NULL（回帰ピン）


def test_dashboard_policy_and_date_shown_when_broker_both_null(client, db):
    _seed_holding(db, "4444", "特定", None)
    _seed_buy_lot(
        db, "4444", "特定", None, "未指定同士の方針", "2026-07-07"
    )
    table = _dashboard(client, db)

    row = _row_for(table, "4444", "特定", None)
    assert _policy_and_date(table, row) == ("未指定同士の方針", "2026-07-07")
