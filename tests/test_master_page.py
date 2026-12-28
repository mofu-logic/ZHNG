"""The dividend/benefit master page: read-only table, modal editor,
sortable columns, truncated long texts with hover tooltips.

#114 以降、判断項目（判断日・判断メモ・方針・売却候補）はマスタでは
なく保有株一覧（ダッシュボード）で表示・編集する。マスタは配当と
優待（benefits が正）のみを扱う。
"""
from conftest import seed_stock_holding

LONG_DESC = "自社製品の詰め合わせセット（年2回、3,000円相当）"
LONG_NOTE = "優待の利回りが改善しているため継続保有の判断としたメモです。"


def _seed_judgment(db, **fields):
    cols = ["code"] + list(fields)
    db.execute(
        f"INSERT INTO stock_judgments({', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * len(cols))})",
        ("9999", *fields.values()),
    )
    db.commit()


def test_master_page_display(client, db):
    seed_stock_holding(db)
    db.execute(
        "UPDATE benefits SET benefit_desc=%s WHERE code='9999'",
        (LONG_DESC,),
    )
    _seed_judgment(
        db, judgment_note=LONG_NOTE, funding_target=True)
    db.commit()
    page = client.get("/master").text
    # Read-only table: no inline form anymore, an edit button instead.
    assert "<form data-code" not in page
    assert 'data-edit-benefit="9999"' in page
    # Sortable columns.
    assert 'class="sortable num" data-type="num" data-sort="benefit_value">優待体感額' in page
    assert 'id="master"' in page
    # Long benefit texts are truncated with the full text in the tip.
    assert LONG_DESC[:20] + "…" in page
    assert 'data-tip="' + LONG_DESC + '"' in page
    # Judgment items no longer appear on the master page.
    assert LONG_NOTE not in page
    assert "売却候補" not in page


def test_sidebar_layout(client, db):
    page = client.get("/master").text
    assert 'id="sidebar"' in page
    assert 'id="sidebar-toggle"' in page
    assert 'class="side-bottom"' in page
    # Main items on top in order, utility items in the bottom group.
    # タブタイトルにも画面名が出るため、サイドバー内だけを見る。
    page = page[page.index('id="sidebar"'):]
    top = page.index("サマリー")
    for label in ("保有銘柄一覧", "注文と株式イベント", "配当・優待マスタ", "購入候補"):
        nxt = page.index(label)
        assert top < nxt
        top = nxt
    bottom = page.index('class="side-bottom"')
    assert bottom > top
    for label in ("設定", "データ更新", "ログ"):
        assert page.index(label) > bottom


def test_judgment_policy_roundtrip_and_dashboard_precedence(client, db):
    seed_stock_holding(db)
    # 方針は銘柄に対して1つ（#582）。買い履歴に方針の複写は無く、
    # 未設定なら保有一覧の方針は空。
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " executed_date, status)"
        " VALUES ('9999', 'テスト銘柄', 800, 100, '2026-01-01',"
        " '約定済')"
    )
    db.commit()
    assert '<td class="nowrap">値上がり</td>' not in client.get("/").text
    # Setting the policy on the judgment makes it authoritative.
    r = client.put(
        "/api/v1/stock-judgments/9999",
        json={"policy": "配当・優待"},
    )
    assert r.status_code == 200
    assert r.json()["policy"] == "配当・優待"
    assert db.execute(
        "SELECT policy FROM stock_judgments WHERE code='9999'"
    ).fetchone()["policy"] == "配当・優待"
    page = client.get("/").text
    assert '<td class="nowrap">配当・優待</td>' in page
    # The dashboard carries the judgment editor parts.
    assert "POLICY_PARTS" in page
    assert "配当・優待" in page


def test_master_created_on_and_help_tip(client, db):
    seed_stock_holding(db)
    page = client.get("/master").text
    # The code cell shows the registration date, not the update date.
    assert "登録" in page
    assert "tip-right" in page
    assert "優待は自身で更新が必要です" in page
    body = client.get("/api/v1/dividend-benefits/9999").json()
    assert body["created_on"] is not None


def test_master_page_date_cells_use_nowrap_class(client, db):
    seed_stock_holding(db)
    db.execute(
        "UPDATE benefits SET created_on='2026-01-20'"
        " WHERE code='9999'"
    )
    _seed_judgment(db, judgment_on="2026-03-15")
    db.commit()
    page = client.get("/master").text
    # The code itself is the shared Yahoo quote link (code_link
    # macro, Issue #95) in its own .code cell; the registration
    # date is a separate .date cell (Issue #288).
    assert ('<td class="code"><a href="https://finance.yahoo.co.jp/'
            'quote/9999" target="_blank" rel="noopener noreferrer">'
            '9999</a></td>') in page
    assert '<td class="date">2026-01-20</td>' in page
    # The judgment date lives on the dashboard now, in a .date cell.
    dash = client.get("/").text
    assert '<td class="date">2026-03-15</td>' in dash
