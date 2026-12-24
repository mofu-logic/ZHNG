"""保存済みソートの初期表示反映（#721）のテスト。

ソート状態は Cookie（sort_<表id>=<キー>:<方向>）に保存し、
サーバが初期描画の時点でその並びで描く。表示後に行を取り直して
差し替える再描画を無くすための土台。旧 localStorage 保存分は
共通スクリプトが Cookie へ移行する（移行初回だけ取り直す）。
"""
from types import SimpleNamespace

from conftest import seed_settings, seed_stock_holding


def _request(cookies):
    return SimpleNamespace(cookies=cookies)


def test_saved_sort_parses_cookie():
    from app.routes.pages.common import saved_sort

    assert saved_sort(_request({"sort_holdings": "cur_price:desc"}),
                      "holdings") == ("cur_price", "desc")
    assert saved_sort(_request({"sort_ai-screening-table": "code:asc"}),
                      "ai-screening-table") == ("code", "asc")


def test_saved_sort_rejects_invalid_values():
    from app.routes.pages.common import saved_sort

    for value in ("", "cur_price", "cur_price:sideways", ":desc",
                  "cur price:desc", "cur_price:desc:extra"):
        assert saved_sort(_request({"sort_holdings": value}),
                          "holdings") == (None, None), value
    assert saved_sort(_request({}), "holdings") == (None, None)


def _seed_two_holdings(db):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A", price=100)
    seed_stock_holding(db, code="2222", name="銘柄B", price=300)


def test_dashboard_initial_render_uses_saved_sort(client, db):
    _seed_two_holdings(db)
    client.cookies.set("sort_holdings", "cur_price:desc")
    page = client.get("/").text
    tbody = page.split('id="holdings-tbody"')[1]
    assert tbody.index("2222") < tbody.index("1111")


def test_candidates_initial_render_uses_saved_sort(client, db):
    seed_settings(db)
    for code, price in (("1111", 100), ("2222", 300)):
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')", (code, f"銘柄{code}"))
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES (%s, '2026-01-05', %s)", (code, price))
        db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    db.commit()
    client.cookies.set("sort_candidates", "close_price:desc")
    page = client.get("/candidates").text
    tbody = page.split('id="candidates-tbody"')[1]
    assert tbody.index("2222") < tbody.index("1111")


def test_restore_does_not_refetch_when_initial():
    """Cookie 由来の復元（initial）では行を取り直さない配線の固定。

    各画面の server-sort-restore ハンドラは、初期描画に反映済みの
    場合（detail.initial）に refresh を呼ばない。旧 localStorage
    からの移行初回だけ取り直す。
    """
    from pathlib import Path

    templates = (Path(__file__).resolve().parent.parent
                 / "web" / "app" / "templates")
    for name in ("dashboard.html", "candidates.html", "master.html",
                 "benefit_memos.html", "ai_screening.html",
                 "_investment_trusts_section.html", "orders.html",
                 "component_catalog.html"):
        src = (templates / name).read_text(encoding="utf-8")
        assert "e.detail.initial" in src, name


def test_policy_checks_are_server_rendered(client, db):
    """方針フィルタのチェックボックスは初期HTMLに含まれる（CLS対策）。"""
    seed_settings(db)
    for path, container in (("/", "f-policy-checks"),
                            ("/ai-screening", "sf-policy-checks")):
        page = client.get(path).text
        box = page.split(f'id="{container}"')[1].split("</div>")[0]
        for part in ("値上がり", "配当", "優待"):
            assert f'value="{part}"' in box, (path, part)
