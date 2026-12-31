"""サイドバーの並びと、判断項目（判断日・判断メモ・方針・売却候補）
が保有銘柄一覧で表示・編集されること（#114）。配当・優待マスタ画面は
#956 で削除し、優待は保有銘柄一覧・購入候補の優待モードで扱う。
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


def test_sidebar_layout(client, db):
    page = client.get("/").text
    assert 'id="sidebar"' in page
    assert 'id="sidebar-toggle"' in page
    assert 'class="side-bottom"' in page
    # Main items on top in order, utility items in the bottom group.
    # タブタイトルにも画面名が出るため、サイドバー内だけを見る。
    page = page[page.index('id="sidebar"'):]
    top = page.index("サマリー")
    assert "配当・優待マスタ" not in page
    for label in ("保有銘柄一覧", "注文と株式イベント", "購入候補"):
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


