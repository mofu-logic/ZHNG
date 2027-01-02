"""Issue #1021 KPIカードをサマリー最上段へ移し、購入候補モードの
「銘柄一覧 ?」を外す。

- KPIカードはサマリー（/summary）の最上段（最初の節より上）に、
  設定（表示／非表示・並び・1行項目数）のとおり出る。
- 銘柄一覧の全モード（保有／優待／購入候補／すべて）にKPIカードは
  出ない。投資信託・保有銘柄の追加／インポートは保有／すべてで
  維持する。
- 購入候補モードに見出し行「銘柄一覧 ?」は出ず、他モードと同じ
  見出しなし（視覚非表示の見出しのみ）になる。
- 設定画面の説明はサマリー前提の文言になる。
"""
import re

from conftest import seed_settings, seed_stock_holding

MODES = ["/stocks/holdings", "/stocks/benefits",
         "/stocks/candidates", "/stocks/all"]


def _card_names(page):
    region = page[page.index('class="kpis'):]
    return re.findall(r'<div class="k">([^<]+)', region)


def test_summary_top_shows_kpi_cards(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/summary").text
    # 最上段：KPIカードが最初の節（株式相場表の取り込み）より上。
    assert page.index('class="kpis kpis-configured"') < \
        page.index("<h2>株式相場表の取り込み</h2>")
    names = _card_names(page)
    assert "保有株 評価額合計" in names
    assert "年間配当（税引き前）" in names
    assert "--kpi-columns: 3" in page


def test_summary_kpi_reflects_saved_config(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    # 保存済み設定（表示2枚・並び・列数5）がそのまま効く。
    from app.core.kpi_cards import CARD_DEFINITIONS
    visible = {"benefit_value_total", "stock_evaluation_total"}
    order = ["benefit_value_total", "stock_evaluation_total"] + [
        c["id"] for c in CARD_DEFINITIONS if c["id"] not in visible]
    cards = [{"id": cid, "visible": cid in visible} for cid in order]
    r = client.put("/api/v1/settings/kpi-cards",
                   json={"columns": 5, "cards": cards})
    assert r.status_code == 200, r.text
    page = client.get("/summary").text
    assert _card_names(page)[:2] == ["優待 体感額合計", "保有株 評価額合計"]
    assert "評価額合計" not in _card_names(page)
    assert "--kpi-columns: 5" in page
    # 再読み込み（別リクエスト）でも同じ。
    assert _card_names(client.get("/summary").text)[:2] == \
        ["優待 体感額合計", "保有株 評価額合計"]


def test_stock_list_modes_have_no_kpi_cards(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    for path in MODES:
        page = client.get(path).text
        assert "kpis-configured" not in page, path
        assert 'id="holdings-kpis"' not in page, path
    # 保有／すべてでは投資信託と主アクションは維持する。
    for path in ("/stocks/holdings", "/stocks/all"):
        page = client.get(path).text
        assert 'id="investment-trusts-section"' in page, path
        assert "保有銘柄の追加" in page, path
        assert "保有銘柄のインポート" in page, path


def test_candidates_mode_has_no_pagehead_help(client, db):
    seed_settings(db)
    page = client.get("/stocks/candidates").text
    assert "リサーチ中の銘柄です" not in page
    assert '<div class="pagehead">' not in page
    assert '<h1 class="visually-hidden">銘柄一覧</h1>' in page


def test_settings_kpi_description_refers_to_summary(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/settings").text
    assert "サマリーの最上段に表示するKPIカード" in page
    assert "銘柄一覧の保有・すべてモードに表示するKPIカード" not in page
