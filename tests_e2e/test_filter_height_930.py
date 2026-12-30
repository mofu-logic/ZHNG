"""フィルタのサイズ統一（案C）の操作スモークテスト（#930）。

保有銘柄一覧のフィルタで、チップ（1行・2行・複合）と
「フィルタをクリア」の高さが56px、1行項目の入力欄・selectが
32px、2行項目の数値入力が22px、チェック・ラジオが16pxに
そろうことを実ブラウザで固定する。
"""


def _sizes(page):
    return page.evaluate(
        """() => {
          const h = el => el.getBoundingClientRect().height;
          const w = el => el.getBoundingClientRect().width;
          const chips = [...document.querySelectorAll(
            '.filters > label, .filters > .filter-item')];
          return {
            chips: chips.map(h),
            clear: h(document.querySelector('#f-clear')),
            text: h(document.querySelector('#f-q')),
            select: h(document.querySelector('#f-account')),
            range: h(document.querySelector('#f-ybuy-max')),
            checkbox: [w(document.querySelector('#f-funding')),
                       h(document.querySelector('#f-funding'))],
            radio: [w(document.querySelector(
                      'input[name="f-policy-match"]')),
                    h(document.querySelector(
                      'input[name="f-policy-match"]'))],
            policyCheck: (() => {
              const el = document.querySelector(
                '#f-policy-checks input[type="checkbox"]');
              return el ? [w(el), h(el)] : null;
            })(),
          };
        }"""
    )


def test_filter_sizes_are_unified(page, app_server):
    page.goto(app_server + "/")
    page.wait_for_selector(".filters > label")
    sizes = _sizes(page)
    assert sizes["chips"], sizes
    for chip in sizes["chips"]:
        assert abs(chip - 56) < 1, sizes
    assert abs(sizes["clear"] - 56) < 1, sizes
    assert abs(sizes["text"] - 32) < 1, sizes
    assert abs(sizes["select"] - 32) < 1, sizes
    assert abs(sizes["range"] - 22) < 1, sizes
    for pair in (sizes["checkbox"], sizes["radio"],
                 sizes["policyCheck"]):
        assert pair is not None, sizes
        assert abs(pair[0] - 16) < 1 and abs(pair[1] - 16) < 1, sizes


def test_filter_chips_are_56px_on_other_screens(page, app_server):
    for path in ("/candidates", "/ai-screening", "/master",
                 "/orders-and-stock-events", "/benefit-memos", "/logs",
                 "/component-catalog"):
        page.goto(app_server + path)
        page.wait_for_selector(".filters")
        heights = page.evaluate(
            """() => [...document.querySelectorAll(
                ".filters > label, .filters > .filter-item, "
                + ".filters > button")]
              .filter(el => el.offsetParent !== null)
              .map(el => el.getBoundingClientRect().height)"""
        )
        assert heights, path
        for height in heights:
            assert abs(height - 56) < 1, (path, heights)
