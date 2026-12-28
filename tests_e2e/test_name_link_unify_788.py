"""Issue #788: 銘柄名リンクの全画面統一（操作スモーク）。

配当・優待マスタと優待メモで銘柄名を実際にクリックし、別タブで
銘柄詳細が開くことを実ブラウザで確認する。あわせて、銘柄名の
.name 表示がリンクの外に残っていないことを両画面で見る。
シード（conftest）: 1111 は優待あり・保有中のため両画面に出る。
"""


def test_master_and_benefit_memos_name_link_opens_detail(
        page, app_server):
    for path in ("/master", "/benefit-memos"):
        page.goto(app_server + path)
        # .name はすべて銘柄詳細への別タブリンクの中にある。
        orphans = page.evaluate(
            """() => [...document.querySelectorAll('span.name')]
              .filter(el => !el.closest('a[href^="/stocks/"]'))
              .map(el => el.textContent)""")
        assert orphans == [], (path, orphans)
        link = page.locator('a[href="/stocks/1111"]').first
        assert link.count() >= 1, path
        assert link.get_attribute("target") == "_blank"
        assert link.get_attribute("rel") == "noopener"
        with page.expect_popup() as popup_info:
            link.click()
        popup = popup_info.value
        popup.wait_for_load_state()
        assert popup.url.endswith("/stocks/1111"), popup.url
        popup.close()
