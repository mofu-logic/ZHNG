"""フィルタ条件の保存・復元（#760）のテスト。

「フィルタをクリア」がある画面（保有銘柄一覧・購入候補・
AIスクリーニング）だけ、フィルタ入力一式を表ごとに Cookie
（filter_<表id>）へ保存し、サーバが初期描画時点で絞り込んで描く。
クリアボタンの無い画面では保存しない（DESIGN.md 第6節）。
"""
from types import SimpleNamespace
from urllib.parse import quote, urlencode

from conftest import seed_settings, seed_stock_holding


def _cookie(params):
    """JS の encodeURIComponent(URLSearchParams.toString()) と同じ形。"""
    return quote(urlencode(params, doseq=True), safe="")


def _request(cookies, query=""):
    from starlette.datastructures import QueryParams

    return SimpleNamespace(cookies=cookies,
                           query_params=QueryParams(query))


def test_saved_filter_parses_cookie_and_whitelists_keys():
    from app.routes.pages.common import saved_filter

    req = _request({"filter_holdings": _cookie(
        [("q", "銘柄B"), ("policy", "配当"), ("policy", "優待"),
         ("sort", "code"), ("evil", "x")])})
    qp = saved_filter(req, "holdings", ("q", "policy"))
    assert qp.get("q") == "銘柄B"
    assert qp.getlist("policy") == ["配当", "優待"]
    assert qp.get("sort") is None
    assert qp.get("evil") is None


def test_saved_filter_rejects_oversized_or_broken_values():
    from app.routes.pages.common import saved_filter

    for value in ("", "%", "q=" + "x" * 5000, "q=" + "あ" * 500):
        qp = saved_filter(_request({"filter_holdings": value}),
                          "holdings", ("q",))
        assert list(qp.multi_items()) == [], value[:20]
    assert list(saved_filter(_request({}), "holdings",
                             ("q",)).multi_items()) == []


def test_url_query_takes_priority_over_saved_filter():
    from app.routes.pages.common import initial_filter

    req = _request({"filter_holdings": _cookie([("q", "2222")])},
                   query="q=1111")
    assert initial_filter(req, "holdings", ("q",)).get("q") == "1111"
    req = _request({"filter_holdings": _cookie([("q", "2222")])})
    assert initial_filter(req, "holdings", ("q",)).get("q") == "2222"


def _seed_two_holdings(db):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A", price=100)
    seed_stock_holding(db, code="2222", name="銘柄B", price=300)


def test_dashboard_initial_render_uses_saved_filter(client, db):
    _seed_two_holdings(db)
    client.cookies.set("filter_holdings", _cookie([("q", "2222")]))
    page = client.get("/").text
    tbody = page.split('id="holdings-tbody"')[1].split("</tbody>")[0]
    assert "2222" in tbody and "1111" not in tbody
    # 入力欄にも復元され、KPI は絞り込みの影響を受けない
    assert 'id="f-q" placeholder="銘柄名・銘柄コード" value="2222"' in page \
        or 'value="2222"' in page.split('id="f-q"')[1][:120]
    assert "保有 2件" in page
    assert "データ数：1件" in page


def test_dashboard_invalid_saved_broker_falls_back(client, db):
    _seed_two_holdings(db)
    client.cookies.set("filter_holdings",
                       _cookie([("broker", "存在しない証券会社")]))
    page = client.get("/").text
    tbody = page.split('id="holdings-tbody"')[1].split("</tbody>")[0]
    assert "1111" in tbody and "2222" in tbody


def test_candidates_initial_render_uses_saved_filter(client, db):
    seed_settings(db)
    for code, priority in (("1111", "A"), ("2222", "B")):
        db.execute("INSERT INTO stocks(code, name, market)"
                   " VALUES (%s, %s, '東証')", (code, f"銘柄{code}"))
        db.execute("INSERT INTO candidates(code, priority)"
                   " VALUES (%s, %s)", (code, priority))
    db.commit()
    client.cookies.set("filter_candidates",
                       _cookie([("priority", "A")]))
    page = client.get("/candidates").text
    tbody = page.split('id="candidates-tbody"')[1].split("</tbody>")[0]
    assert "1111" in tbody and "2222" not in tbody
    assert "データ数：1件" in page


def test_ai_screening_initial_render_uses_saved_filter(client, db):
    _seed_two_holdings(db)
    db.execute("INSERT INTO stocks(code, name, market)"
               " VALUES ('3333', '銘柄C', '東証')")
    db.execute("INSERT INTO candidates(code) VALUES ('3333')")
    db.commit()
    client.cookies.set("filter_ai-screening-table",
                       _cookie([("category", "candidate")]))
    page = client.get("/ai-screening").text
    tbody = page.split('id="ai-screening-tbody"')[1].split("</tbody>")[0] \
        if 'id="ai-screening-tbody"' in page else page
    assert "3333" in tbody
    assert "1111" not in tbody and "2222" not in tbody
    assert "データ数：1件" in page


def test_filter_cookie_wiring_only_on_clear_button_screens():
    """保存の配線はクリアボタンがある3画面だけ（他画面は保存しない）。"""
    from pathlib import Path

    templates = (Path(__file__).resolve().parent.parent
                 / "web" / "app" / "templates")
    for name in ("dashboard.html", "candidates.html",
                 "ai_screening.html"):
        text = (templates / name).read_text()
        assert "saveFilterCookie" in text, name
        assert "フィルタをクリア" in text, name
    for name in ("master.html", "benefit_memos.html", "orders.html",
                 "logs.html", "component_catalog.html"):
        text = (templates / name).read_text()
        assert "saveFilterCookie" not in text, name
        assert "filter_" not in text or "filter-item" in text, name
