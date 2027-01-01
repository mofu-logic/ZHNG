"""Issue #1021: KPIカードのサマリー最上段への移動と、購入候補
モードの「銘柄一覧 ?」削除の操作スモークテスト。

サマリー最上段（最初の節より上）にKPIカードが出ること、設定変更が
サマリーの再読み込み・別タブで反映されること、銘柄一覧の全モードに
KPIカードが出ないこと、購入候補モードに見出し行が出ないことを
実ブラウザで固定する。
"""
from playwright.sync_api import expect

MODES = ["/stocks/holdings", "/stocks/benefits",
         "/stocks/candidates", "/stocks/all"]


def test_kpi_cards_at_summary_top_and_not_in_stock_list(page, app_server):
    page.goto(app_server + "/summary")
    # 見出しラベル「KPIカード」がカード群の上に出る（#1023）。
    heading = page.get_by_role("heading", name="KPIカード", exact=True)
    expect(heading).to_be_visible()
    cards = page.locator("#summary-kpis .kpis-configured .kpi")
    expect(cards.first).to_be_visible()
    assert cards.count() >= 1
    # 最上段：見出しとKPIカードの上端が次の節見出しより上にある。
    pos = page.evaluate(
        """() => {
          const label = [...document.querySelectorAll('main h2')]
            .find(h => h.textContent.trim() === 'KPIカード');
          const kpi = document.querySelector('#summary-kpis');
          const head = [...document.querySelectorAll('main h2')]
            .find(h => h.textContent.trim() === '株式相場表の取り込み');
          return {label: label.getBoundingClientRect().top,
                  kpi: kpi.getBoundingClientRect().top,
                  head: head.getBoundingClientRect().top};
        }""")
    assert pos["label"] < pos["kpi"] < pos["head"], pos

    for path in MODES:
        page.goto(app_server + path)
        expect(page.locator(".kpis-configured")).to_be_hidden()
        expect(page.locator("#summary-kpis")).to_be_hidden()

    # 購入候補モードに見出し行「銘柄一覧 ?」は無い。
    page.goto(app_server + "/stocks/candidates")
    expect(page.locator("main .pagehead")).to_be_hidden()
    # 見出しは視覚非表示（他モードと同じ）。
    h1 = page.locator("main h1")
    expect(h1).to_have_class("visually-hidden")
    box = h1.bounding_box()
    assert box is None or box["height"] <= 1, box


def test_kpi_setting_change_reflects_on_summary_other_tab(page, app_server):
    page.goto(app_server + "/settings")
    expect(page.locator("#kpi-cards tbody tr")).to_have_count(21)
    switch = page.get_by_label("評価額合計を表示", exact=True)
    expect(switch).not_to_be_checked()
    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        switch.click()
    expect(switch).to_be_checked()

    # 別タブでサマリーを開くと反映されている。
    other = page.context.new_page()
    other.goto(app_server + "/summary")
    names = other.locator(
        "#summary-kpis .kpi .k").all_inner_texts()
    assert any(n.startswith("評価額合計") for n in names), names
    # 再読み込みでも保たれる。
    other.reload()
    names = other.locator(
        "#summary-kpis .kpi .k").all_inner_texts()
    assert any(n.startswith("評価額合計") for n in names), names
    other.close()
