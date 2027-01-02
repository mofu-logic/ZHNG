"""Issue #1024: 資産と収入の上昇率を Cookie で保存して復元する。

- 配当・分配金の上昇率は Cookie（income-growth_dividend／
  income-growth_distribution、保存期間1年）に保存し、初期描画で
  サーバが復元する（期間保存・フィルタ保持と同じ方式）。
- URL明示指定（dividend_growth_percent／
  distribution_growth_percent）が保存値より優先する。
- 不正な値・範囲外（-5〜20%の外）は保存なしとして初期値0%へ
  落とす。資産推移グラフ側の前提とは連動しない。
"""
import re

import pytest

from app.core.incomes import resolve_income_growth_percent


def _growth_value(html, element_id):
    m = re.search(
        rf'id="{element_id}"[^>]*value="([^"]*)"', html)
    assert m, element_id
    return m.group(1)


@pytest.mark.parametrize("query,cookie,expected", [
    (None, None, "0"),
    (None, "2", "2"),
    (None, "2.50", "2.5"),
    (None, "-5", "-5"),
    (None, "20", "20"),
    ("3.5", "2", "3.5"),
    ("0", "2", "0"),
    ("bogus", "2", "2"),
    ("21", "2", "2"),
    (None, "bogus", "0"),
    (None, "-5.1", "0"),
    (None, "20.1", "0"),
    (None, "", "0"),
    (None, "nan", "0"),
    (None, "1e2", "0"),
    (None, "007.50", "7.5"),
    (None, "-0.0", "0"),
])
def test_resolve_income_growth_percent(query, cookie, expected):
    assert resolve_income_growth_percent(query, cookie) == expected


def test_assets_page_restores_growth_from_cookie(client):
    client.cookies.set("income-growth_dividend", "2")
    client.cookies.set("income-growth_distribution", "1.5")
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    assert _growth_value(r.text, "income-dividend-growth") == "2"
    assert _growth_value(
        r.text, "income-distribution-growth") == "1.5"


def test_assets_page_url_growth_wins_over_cookie(client):
    client.cookies.set("income-growth_dividend", "2")
    client.cookies.set("income-growth_distribution", "1.5")
    r = client.get(
        "/assets?dividend_growth_percent=3.5")
    assert r.status_code == 200, r.text
    assert _growth_value(r.text, "income-dividend-growth") == "3.5"
    # 明示指定の無い分配金は保存値のまま
    assert _growth_value(
        r.text, "income-distribution-growth") == "1.5"


def test_assets_page_invalid_cookie_falls_back_to_zero(client):
    client.cookies.set("income-growth_dividend", "bogus")
    client.cookies.set("income-growth_distribution", "99")
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    assert _growth_value(r.text, "income-dividend-growth") == "0"
    assert _growth_value(
        r.text, "income-distribution-growth") == "0"


def test_assets_page_growth_cookie_wiring(client):
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    # 入力した値を1年保存する配線（期間保存と同じ方式）
    assert "income-growth_dividend" in r.text
    assert "income-growth_distribution" in r.text
    assert "max-age=31536000" in r.text
    # 説明文が実態（保存される）と食い違わない
    assert "保存されません" not in r.text
    assert "資産推移グラフへの引き継ぎはされません" in r.text


def test_income_partial_has_no_growth_inputs(client):
    # 保存済み年間収入の表示切り替え（部分描画）は表だけを
    # 差し替え、上昇率欄は画面側に残る（切り替えで消えない）。
    r = client.get("/assets/income")
    assert r.status_code == 200, r.text
    assert "income-dividend-growth" not in r.text
    assert "income-distribution-growth" not in r.text
