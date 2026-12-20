"""Issue #582: 方針は銘柄に対して1つ。

旧 #157 の「保有のキーと一致する買付ロットから方針を引き当てる」
合成表示は廃止し、保有一覧の方針は口座区分・証券会社によらず
銘柄の方針（stock_judgments.policy）をそのまま出す。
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
    # 買付日列は保有銘柄一覧の是正で削除されたため、方針だけを返す
    # （購入日の導出そのものは変更していない）。
    policy = row[_header_index(table, "方針")]["text"].strip()
    return policy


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


def _seed_policy(db, code, policy):
    db.execute(
        "INSERT INTO stock_judgments(code, policy) VALUES (%s, %s)"
        " ON CONFLICT(code) DO UPDATE SET policy = EXCLUDED.policy",
        (code, policy),
    )
    db.commit()


def _dashboard(client, db):
    seed_settings(db)
    r = client.get("/")
    assert r.status_code == 200
    return _holdings_table(r.text)


def test_dashboard_policy_same_for_all_accounts_and_brokers(client, db):
    _seed_holding(db, "9999", "NISA", BROKER_A)
    _seed_holding(db, "9999", "特定", BROKER_B)
    _seed_holding(db, "9999", "特定", None)
    _seed_policy(db, "9999", "配当・優待")
    table = _dashboard(client, db)
    for account, broker in (("NISA", BROKER_A), ("特定", BROKER_B),
                            ("特定", None)):
        row = _row_for(table, "9999", account, broker)
        assert _policy_and_date(table, row) == "配当・優待"


def test_dashboard_policy_empty_when_unset(client, db):
    _seed_holding(db, "9999", "特定", BROKER_A)
    table = _dashboard(client, db)
    row = _row_for(table, "9999", "特定", BROKER_A)
    assert _policy_and_date(table, row) == ""
