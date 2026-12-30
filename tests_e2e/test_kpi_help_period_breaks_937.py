"""Issue #937: KPIカードの「？」文案の句点改行の操作スモーク。

実ブラウザで保有銘柄一覧のKPIカードの「？」をホバーして開き、
共有popoverの文言が句点の後ろで改行され、読点では改行され
ないことを確認する。
"""
from playwright.sync_api import expect

STOCK_EVAL_TIP = (
    "保有している全銘柄について「現在値 × 保有株数」を合計した、"
    "今の時価での評価額です。")
ANNUAL_DIVIDEND_TIP = (
    "各銘柄の「1株配当（会社予想）× 保有株数」を合計した、"
    "1年分の配当の見込み額です。\n"
    "税金は引かれていない金額です。\n"
    "1株配当は会社予想です（出典：J-Quants、"
    "無料枠は12週間遅延のため、"
    "直近の修正開示は未反映の可能性があります）。")


def _open_tip(page, index, label, expected):
    cards = page.locator(".kpis-configured .kpi")
    card = cards.nth(index)
    assert card.locator(".k").inner_text().startswith(label)
    help_icon = card.locator(".help")
    help_icon.scroll_into_view_if_needed()
    assert help_icon.get_attribute("data-tip") == expected
    help_icon.hover()
    popover = page.locator("#tooltip-popover")
    expect(popover).to_be_visible()
    assert popover.evaluate("el => el.matches(\x27:popover-open\x27)")
    assert popover.evaluate("el => el.textContent") == expected
    assert popover.evaluate(
        "el => getComputedStyle(el).whiteSpace") == "pre-line"
    page.mouse.move(0, 0)
    expect(popover).to_be_hidden()


def test_kpi_help_opens_with_period_breaks(page, app_server):
    page.goto(app_server + "/")
    # 初期表示の並び：保有株評価額合計が先頭、年間配当予想
    # （税引き前）は8枚目（#939で損益4枚が前に追加）。
    _open_tip(page, 0, "保有株 評価額合計", STOCK_EVAL_TIP)
    _open_tip(
        page, 7, "年間配当予想（税引き前）", ANNUAL_DIVIDEND_TIP)
