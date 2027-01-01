"""Issue #966/#1015: タブ切り替えの View Transitions。

注文と株式イベントのタブ切り替えで same-document の View
Transitions が始まること。銘柄一覧のモード切り替えはモードURL
への遷移（cross-document の View Transitions）で、reduced-motion
でも遷移自体は通ること。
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


def test_holdings_benefit_mode_navigates(page, app_server):
    page.goto(app_server + "/stocks/holdings")
    expect(page.locator("#investment-trusts-section")).to_be_visible()
    page.locator('a.tab[href="/stocks/benefits"]').click()
    expect(page).to_have_url(app_server + "/stocks/benefits")
    expect(page.locator("#investment-trusts-section")).to_be_hidden()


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
    page.goto(app_server + "/stocks/holdings")
    expect(page.locator("#investment-trusts-section")).to_be_visible()
    page.locator('a.tab[href="/stocks/benefits"]').click()
    expect(page).to_have_url(app_server + "/stocks/benefits")
    expect(page.locator("#investment-trusts-section")).to_be_hidden()
