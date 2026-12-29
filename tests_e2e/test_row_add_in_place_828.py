"""Issue #828: 資産・費用画面の行追加で画面がブレないこと。

追加はページ全体の再読み込みではなくその場への行挿入で行い、
処理中表示（「処理中…」）でも表・行の高さが変わらず、追加前後で
スクロール位置が変わらないことを実測で固定する。削除も同じく
再読み込みなしで、合計・空状態・縞が追随すること。
"""
import time

from playwright.sync_api import expect

from helpers import dialog_danger, dialog_ok


def _seed(page, app_server, path, category, n):
    for _ in range(n):
        r = page.request.post(app_server + path,
                              data={"category": category})
        assert r.ok, r.status


def _scroll_button_to(page, label, y=400):
    page.evaluate(
        """([label, y]) => {
          const btn = document.querySelector(
            '[aria-label="' + label + '"]');
          const r = btn.getBoundingClientRect();
          window.scrollBy(0, r.top - y);
        }""", [label, y])
    page.wait_for_timeout(200)


def _geometry(page, label):
    return page.evaluate(
        """(label) => {
          const btn = document.querySelector(
            '[aria-label="' + label + '"]');
          const tbl = btn.closest('table');
          return {
            scrollY: window.scrollY,
            url: location.href,
            btnH: btn.getBoundingClientRect().height,
            tblH: tbl.getBoundingClientRect().height,
            tblW: tbl.getBoundingClientRect().width,
          };
        }""", label)


def _add_with_delayed_post(page, label):
    """POSTを遅らせ、処理中表示の間の寸法を測ってから完了させる。"""
    def delay(route):
        if route.request.method == "POST":
            time.sleep(0.9)
        route.continue_()
    page.route("**/api/v1/*-items", delay)
    try:
        page.get_by_label(label).click(no_wait_after=True)
        page.wait_for_timeout(400)
        busy = _geometry(page, label)
        expect(page.get_by_label(label)).to_have_text("＋", timeout=10000)
    finally:
        page.unroute("**/api/v1/*-items", delay)
    return busy


def test_expenses_add_delete_in_place(page, app_server):
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(app_server + "/expenses")
    _seed(page, app_server, "/api/v1/expense-items", "living_expenses", 12)
    page.reload()
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url) if f == page.main_frame else None)

    label = "税・社会保険の項目を追加する"
    _scroll_button_to(page, label)
    before = _geometry(page, label)
    busy = _add_with_delayed_post(page, label)
    # 処理中表示でボタン・表の高さが変わらない（折り返しで伸びない）
    assert abs(busy["btnH"] - before["btnH"]) <= 1, (before, busy)
    assert abs(busy["tblH"] - before["tblH"]) <= 1, (before, busy)
    assert abs(busy["tblW"] - before["tblW"]) <= 1, (before, busy)

    # 再読み込みなし・スクロール位置不変・名前欄選択状態
    name = page.locator(
        ".expense-section").nth(1).locator(
            "tr[data-item-id] input.expense-name[value='新しい項目']")
    expect(name).to_be_focused()
    selected = name.evaluate(
        "el => [el.selectionStart, el.selectionEnd, el.value.length]")
    assert selected[0] == 0 and selected[1] == selected[2]
    after = _geometry(page, label)
    assert navs == [], navs
    assert "added=" not in after["url"]
    assert abs(after["scrollY"] - before["scrollY"]) <= 1, (before, after)
    expect(page.locator(".expense-section").nth(1).get_by_label(
        "新しい項目の単位")).to_have_value("annual")

    # その場で付け替え・金額変更が即時保存できる（配線が生きている）
    name.fill("項目B")
    name.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    amount = page.get_by_label("項目Bの金額（円／年）")
    amount.fill("30000")
    amount.blur()
    expect(page.locator("#expense-total")).to_have_text("30,000円")

    # 削除も再読み込みなしで、合計が戻る
    page.get_by_label("項目Bを削除する").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.get_by_label("項目Bを削除する")).to_have_count(0)
    expect(page.locator("#expense-total")).to_have_text("0円")
    assert navs == [], navs


def test_assets_add_delete_in_place(page, app_server):
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(app_server + "/assets")
    _seed(page, app_server, "/api/v1/asset-items", "investing", 10)
    page.reload()
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url) if f == page.main_frame else None)

    # 年金資産（掛け金列のある分類）で追加する
    label = "年金資産の項目を追加する"
    _scroll_button_to(page, label)
    before = _geometry(page, label)
    busy = _add_with_delayed_post(page, label)
    assert abs(busy["btnH"] - before["btnH"]) <= 1, (before, busy)
    assert abs(busy["tblH"] - before["tblH"]) <= 1, (before, busy)

    name = page.locator(
        ".asset-section").nth(2).locator(
            "tr[data-item-id] input.asset-name[value='新しい項目']")
    expect(name).to_be_focused()
    after = _geometry(page, label)
    assert navs == [], navs
    assert "added=" not in after["url"]
    assert abs(after["scrollY"] - before["scrollY"]) <= 1, (before, after)
    # 掛け金欄もその場の行に付いている
    expect(page.get_by_label(
        "新しい項目の掛け金（円／月）")).to_have_value("0")

    name.fill("項目C")
    name.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    amount = page.get_by_label("項目Cの金額（円）")
    amount.fill("50000")
    amount.blur()
    expect(page.locator(
        "[data-subtotal-for='pension']")).not_to_have_text("0円")

    page.get_by_label("項目Cを削除する").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.get_by_label("項目Cを削除する")).to_have_count(0)
    assert navs == [], navs
