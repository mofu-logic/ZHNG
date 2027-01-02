"""Issue #883: メニュー名「資産と収入」「費用と税金」への変更。

- サイドメニューの表示名と title が新しい画面名になる。
- 画面見出し（h1）とタブタイトルも同じ画面名に追随する。
- 資産推移グラフの選択欄ラベルも同じ意味として追随する。
- URLパスは /assets・/expenses のまま。一般名詞としての
  「現在の資産」「保存した資産」「資産合計」「費用合計」等は
  機械的に置換しない。
"""
import re


def _title(html):
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    assert m, html[:200]
    return m.group(1).strip()


def test_menu_and_titles_use_new_screen_names(client, db):
    assets = client.get("/assets")
    assert assets.status_code == 200
    html = assets.text
    assert 'href="/assets" title="資産と収入"' in html
    assert '<span class="side-label">資産と収入</span>' in html
    assert 'href="/expenses" title="費用と税金"' in html
    assert '<span class="side-label">費用と税金</span>' in html
    assert "<h1>資産と収入</h1>" in html
    assert _title(html) == "FIRE資産管理 - 資産と収入"
    # 一般名詞は置換しない
    assert "現在の資産" in html
    assert "保存した資産" in html
    assert "資産合計" in html
    assert "資産と収入合計" not in html

    expenses = client.get("/expenses")
    assert expenses.status_code == 200
    html = expenses.text
    assert "<h1>費用と税金</h1>" in html
    assert _title(html) == "FIRE資産管理 - 費用と税金"
    assert '<div class="k">費用合計</div>' in html
    assert "費用と税金合計" not in html


def test_asset_trend_selection_label_uses_new_screen_name(client, db):
    html = client.get("/asset-trend-graph").text
    assert '<label for="edit-asset">資産と収入</label>' in html
    # 分類名としての選択欄はそのまま
    assert '<label for="edit-living">生活費</label>' in html
    assert '<label for="edit-tax">税・社会保険</label>' in html
