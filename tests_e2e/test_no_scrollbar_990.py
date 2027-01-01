"""Issue #990: UI画面全体でスクロールバーを表示しない。

DESIGN.md 第1節の型。保有銘柄一覧と購入候補の通常／優待モード
切り替えで表の横スクロール領域にバーが出ず、スクロール自体は
可能なこと。ページ本体・サイドバー・入力欄・グラフ・ダイアログ
等のスクロール可能領域にも共通に効くこと（将来の領域を含むため、
実画面に無い形は探針要素で確認する）。
"""
from playwright.sync_api import expect

INFO_JS = """(el) => {
  const cs = getComputedStyle(el);
  const bar = getComputedStyle(el, '::-webkit-scrollbar');
  return {
    scrollbarWidth: cs.scrollbarWidth,
    webkitWidth: bar.width,
    webkitHeight: bar.height,
    overflowX: cs.overflowX,
    overflowY: cs.overflowY,
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
    scrollHeight: el.scrollHeight,
    clientHeight: el.clientHeight,
  };
}"""


def _assert_bar_hidden(info, label):
    assert (
        info["scrollbarWidth"] == "none"
        or (info["webkitWidth"] == "0px"
            and info["webkitHeight"] == "0px")
    ), f"{label} のスクロールバーが非表示になっていません: {info}"


def _table_wrap_info(page, table):
    return page.locator(table).evaluate(
        f"(el) => ({INFO_JS})(el.closest('.tblwrap'))")


def _assert_table_scrollable_without_bar(page, table, label):
    info = _table_wrap_info(page, table)
    _assert_bar_hidden(info, label)
    assert info["overflowX"] in ("auto", "scroll"), info
    assert info["scrollWidth"] > info["clientWidth"], (
        f"{label} は横スクロールできる幅のはず: {info}")
    moved = page.locator(table).evaluate(
        """(el) => {
          const wrap = el.closest('.tblwrap');
          wrap.scrollLeft = 120;
          return wrap.scrollLeft;
        }""")
    assert moved > 0, f"{label} を横スクロールできません"


def test_holdings_mode_switch_hides_scrollbar(page, app_server):
    page.set_viewport_size({"width": 900, "height": 500})
    page.goto(app_server + "/")
    expect(page.locator("#holdings tbody tr")).to_have_count(3)
    _assert_table_scrollable_without_bar(
        page, "#holdings", "保有銘柄一覧（通常モード）")

    page.locator(
        '[data-display-mode-tabs="holdings"]'
        ' button[data-display-mode="benefit"]').click()
    expect(page.locator("#holdings-kpis")).to_be_hidden()
    _assert_table_scrollable_without_bar(
        page, "#holdings", "保有銘柄一覧（優待モード）")

    # ページ本体とサイドバーもバーなしでスクロールできる。
    for selector, label in (("html", "ページ本体"),
                            ("body", "ページ本体（body）"),
                            ("#sidebar", "サイドバー")):
        info = page.locator(selector).evaluate(INFO_JS)
        _assert_bar_hidden(info, label)
    scrolled = page.evaluate(
        """() => {
          window.scrollTo(0, 200);
          const sidebar = document.querySelector('#sidebar');
          sidebar.scrollTop = 80;
          return {y: window.scrollY, side: sidebar.scrollTop,
                  sideScrollable:
                    sidebar.scrollHeight > sidebar.clientHeight};
        }""")
    assert scrolled["y"] > 0, "ページ本体をスクロールできません"
    if scrolled["sideScrollable"]:
        assert scrolled["side"] > 0, "サイドバーをスクロールできません"


def test_candidates_mode_switch_hides_scrollbar(page, app_server):
    page.set_viewport_size({"width": 900, "height": 500})
    page.goto(app_server + "/candidates")
    expect(page.locator("#candidates")).to_be_visible()
    _assert_table_scrollable_without_bar(
        page, "#candidates", "購入候補（通常モード）")
    page.locator(
        '[data-display-mode-tabs="candidates"]'
        ' button[data-display-mode="benefit"]').click()
    expect(page.locator(
        "#candidates thead th", has_text="優待更新日")).to_be_visible()
    _assert_table_scrollable_without_bar(
        page, "#candidates", "購入候補（優待モード）")


def test_future_scroll_areas_hide_scrollbar(page, app_server):
    """将来のスクロール領域にも共通に効くこと。

    入力欄（textarea）・グラフの横スクロール領域・ダイアログの
    スクロール領域・任意の新規領域を探針要素で作り、バーが出ず
    スクロール自体は可能なこと、ダイアログの影が残ることを見る。
    """
    page.goto(app_server + "/")
    expect(page.locator("#holdings")).to_be_visible()
    probes = page.evaluate(
        """() => {
          const host = document.createElement('div');
          host.innerHTML = `
            <div id="probe-generic" style="width:100px;height:50px;
              overflow:auto"><div style="width:300px;height:300px">
              </div></div>
            <textarea id="probe-textarea">${'行\\n'.repeat(40)}
              </textarea>
            <div class="chart-scroll" id="probe-chart"
              style="width:100px"><div style="width:300px;height:10px">
              </div></div>
            <div class="dlg-scroll" id="probe-dialog"
              style="width:100px;height:50px">
              <div style="height:300px"></div></div>`;
          document.body.appendChild(host);
          const info = (el) => {
            const cs = getComputedStyle(el);
            const bar = getComputedStyle(el, '::-webkit-scrollbar');
            el.scrollTop = 60;
            el.scrollLeft = 60;
            return {
              scrollbarWidth: cs.scrollbarWidth,
              webkitWidth: bar.width,
              webkitHeight: bar.height,
              overflowX: cs.overflowX,
              overflowY: cs.overflowY,
              scrollWidth: el.scrollWidth,
              clientWidth: el.clientWidth,
              scrollHeight: el.scrollHeight,
              clientHeight: el.clientHeight,
              scrollTop: el.scrollTop,
              scrollLeft: el.scrollLeft,
              backgroundImage: cs.backgroundImage,
            };
          };
          return {
            generic: info(host.querySelector('#probe-generic')),
            textarea: info(host.querySelector('#probe-textarea')),
            chart: info(host.querySelector('#probe-chart')),
            dialog: info(host.querySelector('#probe-dialog')),
          };
        }""")
    for label, info in probes.items():
        _assert_bar_hidden(info, label)
    assert probes["generic"]["scrollTop"] > 0
    assert probes["generic"]["scrollLeft"] > 0
    assert probes["textarea"]["scrollTop"] > 0
    assert probes["chart"]["scrollLeft"] > 0
    assert probes["dialog"]["scrollTop"] > 0
    # 続きがあることを示す影（グラデーション）は壊さない。
    assert "gradient" in probes["dialog"]["backgroundImage"]
