"""購入候補一覧の銘柄名リンク化（ろじさん決定、2026-12-09）のテスト。

仕様:
- 購入候補画面の銘柄名は、保有銘柄一覧と同じ形のリンクにする:
  <a href="/stocks/{銘柄コード}" target="_blank" rel="noopener">
  <span class="name">銘柄名</span></a>
  （保有側の実物は web/app/templates/dashboard_rows.html）。
- 初期表示（GET /candidates）とフィルタ後の行フラグメント
  （GET /stocks/candidates/rows、candidates_rows.html）の両方で一貫すること。
- 銘柄コードの Yahoo リンク（code_link マクロ）は変更しない。
- CSV エクスポートの内容は変更しない（銘柄名はプレーンテキストのまま）。

Red の見込み（実装前の現行コード）:
- candidates_rows.html の銘柄名は <span class="name"> のプレーン
  テキストでリンクが無いため、(a)(b) は「リンクが無い」という
  仕様未達として失敗する。(c)(d) は従来どおりで合格する想定。
"""
import csv
import io

from bs4 import BeautifulSoup

_ROWS = [
    ("4001", "ガンマ"),
    ("4002", "アルファ"),
]


def _seed(db):
    for seq, (code, name) in enumerate(_ROWS, start=1):
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO candidates(code, added_at) VALUES"
            " (%s, '2026-01-01 10:00:00+09'::timestamptz"
            " + (%s || ' days')::interval)",
            (code, seq),
        )
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " prev_close, dividend_forecast, dividend_yield, per, pbr,"
            " equity_ratio) VALUES (%s, '2026-04-01', 1000, 900, 40,"
            " 4.0, 10, 1.0, 50)",
            (code,),
        )
    db.commit()


def _soup(html):
    return BeautifulSoup(html, "html.parser")


def _row_for(html, code):
    for tr in _soup(html).find_all("tr"):
        if code in str(tr):
            return tr
    raise AssertionError(f"銘柄コード {code} の行がありません")


def _name_link(html, code, name):
    """行内の銘柄名リンク（<a>）を返す。無ければ None。"""
    row = _row_for(html, code)
    for a in row.find_all("a"):
        if a.get_text(strip=True) == name:
            return a
    return None


def _assert_name_link(html, code, name):
    a = _name_link(html, code, name)
    assert a is not None, (
        f"{code} の銘柄名 {name!r} がリンクになっていません"
    )
    assert a.get("href") == f"/stocks/{code}", a
    assert a.get("target") == "_blank", a
    assert "noopener" in (a.get("rel") or []), a
    # 保有側と同じ形: リンクの中に span.name で銘柄名が入る。
    span = a.find("span", class_="name")
    assert span is not None, a
    assert span.get_text(strip=True) == name, a


def _assert_yahoo_code_link(html, code):
    row = _row_for(html, code)
    links = [
        a for a in row.find_all("a")
        if a.get("href") == f"https://finance.yahoo.co.jp/quote/{code}"
    ]
    assert links, f"{code} の Yahoo リンクがありません"
    a = links[0]
    assert a.get_text(strip=True) == code, a
    assert a.get("target") == "_blank", a
    assert "noopener" in (a.get("rel") or []), a


# ---------------------------------------------------------- (a) 初期表示

def test_page_name_is_stock_detail_link(client, db):
    _seed(db)
    page = client.get("/candidates")
    assert page.status_code == 200, page.text[:400]
    for code, name in _ROWS:
        _assert_name_link(page.text, code, name)


def test_page_name_link_uses_own_code(client, db):
    _seed(db)
    page = client.get("/candidates").text
    row = str(_row_for(page, "4002"))
    assert "/stocks/4001" not in row
    _assert_name_link(page, "4002", "アルファ")


# ---------------------------------------------------- (b) 行フラグメント

def test_rows_fragment_name_is_stock_detail_link(client, db):
    _seed(db)
    r = client.get("/stocks/candidates/rows")
    assert r.status_code == 200, r.text[:400]
    for code, name in _ROWS:
        _assert_name_link(r.text, code, name)


def test_rows_fragment_filtered_name_is_stock_detail_link(client, db):
    _seed(db)
    r = client.get("/stocks/candidates/rows", params={"sort": "code", "dir": "desc"})
    assert r.status_code == 200, r.text[:400]
    for code, name in _ROWS:
        _assert_name_link(r.text, code, name)


# ------------------------------------------------- (c) Yahoo リンク不変

def test_page_code_yahoo_link_preserved(client, db):
    _seed(db)
    page = client.get("/candidates").text
    for code, _name in _ROWS:
        _assert_yahoo_code_link(page, code)


def test_rows_fragment_code_yahoo_link_preserved(client, db):
    _seed(db)
    fragment = client.get("/stocks/candidates/rows").text
    for code, _name in _ROWS:
        _assert_yahoo_code_link(fragment, code)


# ------------------------------------------------------- (d) CSV は不変

def test_csv_export_name_is_plain_text(client, db):
    _seed(db)
    r = client.get("/stocks/candidates/export.csv")
    assert r.status_code == 200, r.text[:400]
    text = r.content.decode("utf-8-sig")
    # CSV にリンクの HTML や詳細画面のパスが混入しないこと。
    assert "<a" not in text
    assert "/stocks/" not in text
    rows = list(csv.reader(io.StringIO(text, newline="")))
    header, body = rows[0], rows[1:]
    name_idx = header.index("銘柄名")
    code_idx = header.index("銘柄コード")
    by_code = {row[code_idx]: row[name_idx] for row in body}
    assert by_code == {"4001": "ガンマ", "4002": "アルファ"}
