"""Issue #1029: 銘柄一覧の全モードに「株式」の見出しを揃える。

保有・すべてモードにだけあった「株式」見出し（h2）を、優待・
購入候補モードにも同じ文言・同じ位置（タブ／候補登録の下、
フィルタの上）で出す。投資信託の見出しは従来どおり保有・
すべてだけ。
"""
from bs4 import BeautifulSoup

from conftest import seed_settings, seed_stock_holding

MODES = ("/stocks/holdings", "/stocks/benefits",
         "/stocks/candidates", "/stocks/all")


def test_stock_heading_aligned_across_modes(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    for path in MODES:
        page = client.get(path).text
        soup = BeautifulSoup(page, "html.parser")
        headings = [h.get_text(strip=True) for h in soup.find_all("h2")]
        assert headings.count("株式") == 1, (path, headings)
        # 位置は他モードと同じく、タブの下・フィルタの上。
        assert page.index('<div class="tabs">') < \
            page.index("<h2>株式</h2>") < \
            page.index('class="filters'), path
        # 候補登録フォームがあるモードでは、その下に出る
        # （すべてモードの既存の並びに合わせる）。
        if 'id="candidate-form"' in page:
            assert page.index('id="candidate-form"') < \
                page.index("<h2>株式</h2>"), path
        # 投資信託の表と見出しは従来どおり保有・すべてだけ。
        expect_trusts = path in ("/stocks/holdings", "/stocks/all")
        assert ("<h2>投資信託</h2>" in page) == expect_trusts, path
