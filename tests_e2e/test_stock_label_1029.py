"""Issue #1029: 銘柄一覧の「株式」見出しの操作スモーク。

優待・購入候補モードにも他モードと同じ「株式」見出しが、
タブの下・フィルタの上に見えることを実ブラウザで固定する
（表示のみの変更）。
"""
from playwright.sync_api import expect

MODES = ["/stocks/holdings", "/stocks/benefits",
         "/stocks/candidates", "/stocks/all"]


def test_stock_heading_aligned_across_modes(page, app_server):
    for path in MODES:
        page.goto(app_server + path)
        heading = page.locator("main h2", has_text="株式")
        # 「株式相場表」等の別見出しと混ざらないよう完全一致で数える。
        exact = [h for h in heading.all()
                 if h.inner_text().strip() == "株式"]
        assert len(exact) == 1, path
        expect(exact[0]).to_be_visible()
        tabs_box = page.locator("main .tabs").bounding_box()
        heading_box = exact[0].bounding_box()
        filters_box = page.locator("main .filters").first.bounding_box()
        assert tabs_box["y"] < heading_box["y"] < filters_box["y"], path
