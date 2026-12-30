"""銘柄名列・ファンド名列の最小幅280pxの操作スモークテスト（#924）。

狭い画面幅でも名前列が280pxを下回らず、表全体が横スクロールする
形を実ブラウザで固定する。投資信託のファンド列も含める。
"""


def _name_column_widths(page):
    return page.evaluate(
        """() => [...document.querySelectorAll(
            '#holdings th.name-col, #investment-trusts th.name-col')]
          .map(el => ({text: el.textContent.trim(),
                       width: el.getBoundingClientRect().width}))"""
    )


def test_name_columns_keep_min_width_on_narrow_screen(page, app_server, db_url):
    import psycopg
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO investment_trusts(fund_name, broker, units,"
            " base_price_yen, avg_acquisition_amount_yen, base_date)"
            " VALUES ('テストファンド', 'テスト証券', 10000, 10000, 9000, CURRENT_DATE)"
        )
    page.set_viewport_size({"width": 700, "height": 800})
    page.goto(app_server + "/")
    page.wait_for_selector("#holdings tbody tr")
    page.wait_for_selector("#investment-trusts tbody tr")
    widths = _name_column_widths(page)
    assert [w["text"] for w in widths] == ["銘柄名", "ファンド"], widths
    for w in widths:
        assert w["width"] >= 279, w
    # 表は枠の中で横スクロールできる（名前列を縮めて収めない）。
    scrollable = page.evaluate(
        """() => [...document.querySelectorAll(
            '#holdings, #investment-trusts')]
          .map(t => { const wrap = t.closest('.tblwrap');
                      return wrap.scrollWidth > wrap.clientWidth; })"""
    )
    assert all(scrollable), scrollable
