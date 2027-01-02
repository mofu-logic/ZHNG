"""Issue #1029: 銘柄一覧の全モードに「株式」の見出しを揃える。

保有・すべてモードにだけあった「株式」見出し（h2）を、優待・
購入候補モードにも同じ文言・同じ位置（タブの下、フィルタの
上）で出す。投資信託の見出しは従来どおり保有・すべてだけ。

候補登録フォームの位置（Issue #1040・#1048）: 購入候補・
すべて両モードとも見出しの下の主アクション行に置く。すべて
モードでは「保有銘柄の追加」「保有銘柄のインポート」の右に
並び、購入候補モードでは行の中は登録フォームだけになる。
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
        if path == "/stocks/all":
            # すべてモード（#1040）: 見出しの下に、保有銘柄の
            # 追加・インポート・候補登録フォームの順で並び、
            # フィルタより上にある。
            assert page.index("<h2>株式</h2>") < \
                page.index('id="holding-add-open"') < \
                page.index('id="holding-import-open"') < \
                page.index('id="candidate-form"') < \
                page.index('class="filters'), path
        elif 'id="candidate-form"' in page:
            # 購入候補モード（#1048）: すべてモードと同じく
            # 見出しの下の主アクション行に候補登録フォームだけが
            # 並び、フィルタより上にある。
            assert page.index("<h2>株式</h2>") < \
                page.index('<div class="action-row-10">') < \
                page.index('id="candidate-form"') < \
                page.index('class="filters'), path
            assert 'id="holding-add-open"' not in page, path
            assert 'id="holding-import-open"' not in page, path
        # 投資信託の表と見出しは従来どおり保有・すべてだけ。
        expect_trusts = path in ("/stocks/holdings", "/stocks/all")
        assert ("<h2>投資信託</h2>" in page) == expect_trusts, path
