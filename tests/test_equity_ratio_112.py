"""Issue #112: 購入候補の一覧の自己資本比率カラム。

自己資本比率・PBR・ROEはJ-Quants財務サマリーから計算して
反映される（#502）。ここでは一覧表示の契約だけを固定する。
"""
import re


def _seed_candidate(db, equity_ratio=42.5):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('7777', '候補', '東証（プライム）')")
    db.execute("INSERT INTO candidates(code) VALUES ('7777')")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, per, pbr, equity_ratio)"
        " VALUES ('7777', '2026-12-17', 1000, 990, 11.17, 1.23, %s)",
        (equity_ratio,))
    db.commit()


def test_candidate_list_api_includes_equity_ratio(client, db):
    _seed_candidate(db)
    listed = client.get("/api/v1/candidates").json()
    assert [c["code"] for c in listed] == ["7777"]
    assert listed[0]["equity_ratio"] == 42.5
    assert listed[0]["per"] == 11.17
    assert listed[0]["pbr"] == 1.23


def test_candidate_list_api_equity_ratio_none_when_missing(client, db):
    _seed_candidate(db, equity_ratio=None)
    listed = client.get("/api/v1/candidates").json()
    assert listed[0]["equity_ratio"] is None


def _num_cells(page, code="7777"):
    m = re.search(r"<tr>\s*<td class=\"code\">.*?%s.*?</tr>" % code,
                  page, re.S)
    assert m is not None
    return re.findall(
        r'<td class="num[^"]*" data-v="([^"]*)">([^<]*)</td>', m.group(0))


def test_candidates_page_shows_equity_ratio_column_after_pbr(client, db):
    _seed_candidate(db)
    page = client.get("/candidates").text
    assert 'data-sort="equity_ratio"' in page
    assert 'data-column-label="自己資本比率"' in page
    assert page.index('data-column-label="PBR"') < page.index(
        'data-column-label="自己資本比率"')
    assert page.index('data-column-label="自己資本比率"') < page.index(
        'data-column-label="方針"')
    cells = _num_cells(page)
    assert len(cells) == 10
    assert cells[5] == ("42.5", "42.50%")


def test_candidates_page_missing_equity_ratio_shows_dash(client, db):
    _seed_candidate(db, equity_ratio=None)
    page = client.get("/candidates").text
    cells = _num_cells(page)
    assert len(cells) == 10
    assert cells[5] == ("0", "―")


def test_other_pages_do_not_show_equity_ratio(client, db):
    assert "自己資本比率" not in client.get("/").text
    assert "自己資本比率" not in client.get("/summary").text
