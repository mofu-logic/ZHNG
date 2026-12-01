"""Issue #135 分割PR 135b: 保有株一覧（ダッシュボード）に証券会社列を追加する。

仕様（2026-12-01 ユーザー決定を含む）が定める契約を、実装に先立って
失敗するテストで固定する。対象はダッシュボード画面（GET /）の
保有株一覧テーブル（id="holdings"）:

1. 見出し「証券会社」の列がある。保有はキー（銘柄 × 口座区分 ×
   証券会社）単位で行が分かれており、その証券会社を表示する。
2. 証券会社列は表のカラムソート共通機能の対象で、既存の文字列列と
   同じく class="sortable" data-type="str" の形にする。
3. 列の位置は口座列の隣（キーの並びに沿う位置）とする。ここでは
   隣接までを固定し、それ以上の厳密な位置は固定しない。
4. 証券会社が未指定（NULL）の保有行では、証券会社列は空欄にする。
   「未指定」や「—」とは表示しない。

Red の確認（想定）: 現行のダッシュボードには証券会社列が無く
（クエリもテンプレートも broker を扱っていない）、見出しの存在・
ソート対象・隣接・各行の表示内容のアサーションで失敗する想定。
セットアップ由来のエラー（DB 接続・スキーマ）では失敗しないこと。
"""
from html.parser import HTMLParser

from conftest import seed_settings

BROKER = "テスト証券"
OTHER_BROKER = "他証券"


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


def _row_for_code(table, code):
    for row in table["rows"]:
        if row and row[0]["text"].strip() == code:
            return row
    raise AssertionError(f"no holdings row for code {code!r}")


def _seed_holding(db, code, name, broker, account_type="特定"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT (code) DO NOTHING",
        (code, name),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price, shares)"
        " VALUES (%s, %s, %s, 800, 100)",
        (code, account_type, broker),
    )
    db.commit()


def _dashboard(client, db):
    seed_settings(db)
    r = client.get("/")
    assert r.status_code == 200
    return r.text


def test_dashboard_holdings_table_has_broker_header(client, db):
    _seed_holding(db, "1111", "銘柄甲", BROKER)
    table = _holdings_table(_dashboard(client, db))
    _header_index(table, "証券会社")


def test_dashboard_broker_header_is_sortable_str(client, db):
    _seed_holding(db, "1111", "銘柄甲", BROKER)
    table = _holdings_table(_dashboard(client, db))
    header = table["headers"][_header_index(table, "証券会社")]
    classes = header["attrs"].get("class", "").split()
    assert "sortable" in classes, header["attrs"]
    assert header["attrs"].get("data-type") == "str", header["attrs"]


def test_dashboard_broker_header_is_adjacent_to_account_header(client, db):
    _seed_holding(db, "1111", "銘柄甲", BROKER)
    table = _holdings_table(_dashboard(client, db))
    broker_idx = _header_index(table, "証券会社")
    account_idx = _header_index(table, "口座")
    assert abs(broker_idx - account_idx) == 1, (
        f"証券会社 (index {broker_idx}) must sit next to 口座 "
        f"(index {account_idx})"
    )


def test_dashboard_broker_cell_shows_broker_name(client, db):
    _seed_holding(db, "1111", "銘柄甲", BROKER)
    table = _holdings_table(_dashboard(client, db))
    idx = _header_index(table, "証券会社")
    row = _row_for_code(table, "1111")
    assert len(row) > idx, "row has no cell under the 証券会社 header"
    assert row[idx]["text"].strip() == BROKER


def test_dashboard_broker_cell_blank_when_broker_unspecified(client, db):
    _seed_holding(db, "2222", "銘柄乙", None)
    table = _holdings_table(_dashboard(client, db))
    idx = _header_index(table, "証券会社")
    row = _row_for_code(table, "2222")
    assert len(row) > idx, "row has no cell under the 証券会社 header"
    cell = row[idx]["text"].strip()
    assert cell == "", (
        f"unspecified broker must render blank, got {cell!r} "
        "(「未指定」や「—」とは表示しない)"
    )
    row_text = "".join(c["text"] for c in row)
    assert "未指定" not in row_text


def test_dashboard_same_stock_account_different_brokers_show_each_broker(
    client, db
):
    # Same stock x account type, different brokers: the holdings are
    # separate key rows and each row shows its own broker.
    _seed_holding(db, "3333", "銘柄丙", BROKER)
    _seed_holding(db, "3333", "銘柄丙", OTHER_BROKER)
    _seed_holding(db, "3333", "銘柄丙", None)
    table = _holdings_table(_dashboard(client, db))
    idx = _header_index(table, "証券会社")
    rows = [
        row for row in table["rows"] if row and row[0]["text"].strip() == "3333"
    ]
    assert len(rows) == 3, f"expected 3 key rows for 3333, got {len(rows)}"
    shown = sorted(row[idx]["text"].strip() for row in rows)
    assert shown == ["", BROKER, OTHER_BROKER]
