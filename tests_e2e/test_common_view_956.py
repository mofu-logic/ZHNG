"""Issue #956: 表示モード切り替えと優待編集の操作スモークテスト。

保有銘柄一覧で優待モードへ切り替えるとKPI・投資信託が隠れて
優待の列が出て、「優待を編集」で保存まで通ること。モードと
列の表示は画面×モードごとに保存され、開き直しても残ること。
購入候補でもモード切り替えが効くこと。
"""
from playwright.sync_api import expect

ROWS = "#holdings tbody tr"
PANEL = ".tbltoolbar:has(#f-count) [data-column-toggle-panel]"
TOGGLE_BTN = ".tbltoolbar:has(#f-count) button[data-column-toggle-btn]"


def _header(page, table, name):
    idx = page.evaluate(
        """([table, name]) => {
          const ths = [...document.querySelectorAll(table + ' thead th')];
          return ths.findIndex(
            th => th.textContent.replace(/ [▲▼]$/, '').trim() === name);
        }""",
        [table, name],
    )
    assert idx >= 0, name
    return page.locator(f"{table} thead th >> nth={idx}")


def test_holdings_benefit_mode_edit_and_persistence(page, app_server):
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)
    # 通常モード: KPIが見え、優待更新日は隠れている。
    expect(page.locator("#holdings-kpis")).to_be_visible()
    expect(_header(page, "#holdings", "優待更新日")).to_be_hidden()
    expect(_header(page, "#holdings", "優待")).to_be_visible()

    page.locator(
        '[data-display-mode-tabs="holdings"]'
        ' button[data-display-mode="benefit"]').click()
    expect(page.locator("#holdings-kpis")).to_be_hidden()
    expect(page.locator("#investment-trusts-section")).to_be_hidden()
    expect(_header(page, "#holdings", "優待更新日")).to_be_visible()
    expect(_header(page, "#holdings", "権利確定月")).to_be_visible()
    expect(_header(page, "#holdings", "口座")).to_be_hidden()

    # 優待を編集して保存まで通る。
    page.locator('[data-edit-benefit="1111"]').click()
    dlg = page.locator("body > dialog.dlg").last
    expect(dlg.locator(".dlg-title")).to_contain_text("優待の編集")
    dlg.locator("label", has_text="優待内容").locator("input").fill(
        "自社製品詰め合わせ")
    dlg.get_by_role("button", name="保存", exact=True).click()
    expect(page.locator(ROWS).first).to_contain_text("自社製品詰め合わせ")

    # 優待モードで権利確定月を隠すと保存され、開き直しても残る。
    page.click(TOGGLE_BTN)
    expect(page.locator(PANEL)).to_be_visible()
    page.locator(PANEL).locator(
        "label", has_text="権利確定月").locator(
        "input[type=checkbox]").uncheck()
    expect(_header(page, "#holdings", "権利確定月")).to_be_hidden()
    # 複数列の保存（カンマ区切りの符号化）も効くこと。
    page.locator(PANEL).locator(
        "label", has_text="優待内容").locator(
        "input[type=checkbox]").uncheck()
    expect(_header(page, "#holdings", "優待内容")).to_be_hidden()
    page.reload()
    expect(page.locator(ROWS)).to_have_count(3)
    expect(page.locator("#holdings-kpis")).to_be_hidden()
    expect(_header(page, "#holdings", "権利確定月")).to_be_hidden()
    expect(_header(page, "#holdings", "優待内容")).to_be_hidden()
    expect(_header(page, "#holdings", "優待更新日")).to_be_visible()

    # 通常モードへ戻すとKPIが戻り、優待モード側の保存は残る。
    page.locator(
        '[data-display-mode-tabs="holdings"]'
        ' button[data-display-mode="normal"]').click()
    expect(page.locator("#holdings-kpis")).to_be_visible()
    expect(_header(page, "#holdings", "口座")).to_be_visible()
    page.locator(
        '[data-display-mode-tabs="holdings"]'
        ' button[data-display-mode="benefit"]').click()
    expect(_header(page, "#holdings", "権利確定月")).to_be_hidden()
    # モードの初期表示に戻すと権利確定月が戻る。
    page.click(TOGGLE_BTN)
    page.locator(PANEL).get_by_role(
        "button", name="モードの初期表示に戻す", exact=True).click()
    expect(_header(page, "#holdings", "権利確定月")).to_be_visible()
    expect(_header(page, "#holdings", "優待内容")).to_be_visible()


def test_candidates_benefit_mode_columns(page, app_server):
    page.goto(app_server + "/candidates")
    expect(_header(page, "#candidates", "優待更新日")).to_be_hidden()
    expect(_header(page, "#candidates", "前日比")).to_be_visible()
    page.locator(
        '[data-display-mode-tabs="candidates"]'
        ' button[data-display-mode="benefit"]').click()
    expect(_header(page, "#candidates", "優待更新日")).to_be_visible()
    expect(_header(page, "#candidates", "優待内容")).to_be_visible()
    expect(_header(page, "#candidates", "方針")).to_be_visible()
    expect(_header(page, "#candidates", "前日比")).to_be_hidden()
    page.reload()
    expect(_header(page, "#candidates", "優待更新日")).to_be_visible()
