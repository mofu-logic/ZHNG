"""Issue #966: 表示モード・タブ切り替えの View Transitions。

保有銘柄一覧の優待モード切り替えと、注文と株式イベントのタブ
切り替えで same-document の View Transitions が始まること。
prefers-reduced-motion では遷移せず即時切り替えになること。
"""
from playwright.sync_api import expect

INSTRUMENT = """() => {
  window.__vtCount = 0;
  const orig = document.startViewTransition
    ? document.startViewTransition.bind(document) : null;
  if (orig) {
    document.startViewTransition = (cb) => {
      window.__vtCount += 1;
      return orig(cb);
    };
  }
}"""


def _vt_count(page):
    return page.evaluate("() => window.__vtCount")


def test_holdings_benefit_mode_uses_view_transition(page, app_server):
    page.goto(app_server + "/")
    expect(page.locator("#holdings-kpis")).to_be_visible()
    page.evaluate(INSTRUMENT)
    page.locator(
        "[data-display-mode-tabs=\"holdings\"]"
        " button[data-display-mode=\"benefit\"]").click()
    expect(page.locator("#holdings-kpis")).to_be_hidden()
    assert _vt_count(page) >= 1


def test_orders_tab_uses_view_transition(page, app_server):
    page.goto(app_server + "/orders-and-stock-events")
    expect(page.locator("#panel-buy")).to_be_visible()
    page.evaluate(INSTRUMENT)
    page.locator(".tab[data-tab=\"sell\"]").click()
    expect(page.locator("#panel-sell")).to_be_visible()
    expect(page.locator("#panel-buy")).to_be_hidden()
    assert _vt_count(page) >= 1


def test_reduced_motion_switches_without_transition(page, app_server):
    page.emulate_media(reduced_motion="reduce")
    page.goto(app_server + "/")
    expect(page.locator("#holdings-kpis")).to_be_visible()
    page.evaluate(INSTRUMENT)
    page.locator(
        "[data-display-mode-tabs=\"holdings\"]"
        " button[data-display-mode=\"benefit\"]").click()
    expect(page.locator("#holdings-kpis")).to_be_hidden()
    assert _vt_count(page) == 0
