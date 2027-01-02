"""Issue #1008: 年間収入の操作スモーク。

実ブラウザで、資産と収入画面の年間収入節（配当・分配金の固定
行、任意項目の追加・編集・小計追随、名前をつけて保存と
切り替え）と、資産推移グラフ画面（使う保存の年間収入、運用
2行目の上昇率、年次表の年間収入列）を通す。
"""
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_ok


def test_annual_income_add_edit_and_save(page, app_server):
    page.goto(app_server + "/assets")
    section = page.locator("#income-section")
    expect(section.locator("h2")).to_have_text("年間収入")
    # 配当・分配金は最上部に固定（削除ボタンなし）
    rows = section.locator("tr.income-row")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("配当")
    expect(rows.nth(1)).to_contain_text("分配金")
    expect(section.get_by_role(
        "button", name="配当予想から取り込む")).to_have_count(1)
    expect(section.get_by_role(
        "button", name="分配金予想から取り込む")).to_have_count(1)
    expect(page.locator("#income-chart")).to_have_count(1)
    # 積み上げグラフの凡例（#1010）。任意項目が無い間は
    # 「その他」の凡例を出さない
    legend = page.locator("#income-chart-legend")
    expect(legend).to_contain_text("配当")
    expect(legend).to_contain_text("分配金")
    expect(page.locator("#income-legend-other")).to_be_hidden()

    # 配当の金額を入れると小計が追随する
    dividend = page.get_by_label("配当の金額")
    dividend.fill("120000")
    dividend.blur()
    expect(page.locator("#income-subtotal")).to_have_text(
        "120,000円")

    # 任意項目を追加して定期的・毎月で入れる（末尾に入る）
    page.get_by_label("年間収入の項目を追加する").click()
    rows = section.locator("tr.income-row")
    expect(rows).to_have_count(3)
    name = rows.nth(2).locator("[data-field='name']")
    expect(name).to_be_focused()
    name.fill("給与")
    name.blur()
    page.get_by_label("給与のタイプ").select_option("periodic")
    page.get_by_label("給与の払い方").select_option("monthly")
    amount = page.get_by_label("給与の金額")
    amount.fill("200000")
    amount.blur()
    expect(rows.nth(2).locator("[data-annual-for]")).to_have_text(
        "2,400,000円")
    expect(page.locator("#income-subtotal")).to_have_text(
        "2,520,000円")
    # 任意項目は「その他」として積み上がり、凡例にも出る（#1010）
    expect(page.locator("#income-legend-other")).to_be_visible()
    datasets = page.evaluate(
        "() => Chart.getChart("
        "document.getElementById('income-chart'))"
        ".data.datasets.map(d => ({label: d.label,"
        " first: d.data[0], second: d.data[1]}))")
    assert datasets == [
        {"label": "配当", "first": 120000, "second": 120000},
        {"label": "分配金", "first": 0, "second": 0},
        {"label": "その他", "first": 2400000, "second": 2400000},
    ]

    # 上昇率は Cookie に保存され、再読み込みでも復元される
    # （Issue #1024）
    growth = page.get_by_label("配当の上昇率")
    growth.fill("2")
    growth.blur()
    # 上昇率は配当の系列にだけ掛かる（2年目=120,000×1.02）
    datasets = page.evaluate(
        "() => Chart.getChart("
        "document.getElementById('income-chart'))"
        ".data.datasets.map(d => d.data[1])")
    assert datasets == [122400, 0, 2400000]
    page.reload()
    expect(page.get_by_label("配当の上昇率")).to_have_value("2")
    expect(page.locator("#income-subtotal")).to_have_text(
        "2,520,000円")

    # 名前をつけて保存し、現在の年間収入へ戻せる
    page.locator("#saved-income-save-as").click()
    page.locator("#saved-income-save-as-name").fill("想定A")
    page.locator("#saved-income-save-as-submit").click()
    expect(page.locator("#saved-income-select")).to_have_value(
        page.locator(
            "#saved-income-select option").nth(1)
        .get_attribute("value"))
    # 保存済み表示への切り替え完了を待ってから現在へ戻す
    expect(page.locator("#saved-income-delete")).to_be_enabled()
    page.locator("#saved-income-select").select_option("")
    expect(page.locator("#saved-income-delete")).to_be_disabled()
    expect(page.locator("#income-subtotal")).to_have_text(
        "2,520,000円")

    # 任意項目は削除できる
    section = page.locator("#income-section")
    section.get_by_label("給与を削除する").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(section.locator("tr.income-row")).to_have_count(2)
    expect(page.locator("#income-subtotal")).to_have_text(
        "120,000円")


def test_trend_graph_income_fields(page, app_server):
    page.goto(app_server + "/asset-trend-graph")
    expect(page.get_by_label("年間収入", exact=True)).to_have_count(1)
    expect(page.get_by_label("配当の上昇率")).to_have_value("0")
    expect(page.get_by_label("分配金の上昇率")).to_have_value("0")
    head = page.locator("#yearly-head")
    expect(head).to_contain_text("公的年金収入")
    expect(head).to_contain_text("年間収入")
    # 上昇率を変えると下書きになり、上書き保存で確定する
    growth = page.get_by_label("配当の上昇率")
    growth.fill("2")
    growth.blur()
    expect(page.locator("#overwrite-combo")).to_be_enabled()
    page.locator("#overwrite-combo").click()
    expect(page.locator("#overwrite-combo")).to_be_disabled()
    page.reload()
    expect(page.get_by_label("配当の上昇率")).to_have_value("2")


def test_income_growth_cookie_restore(page, app_server):
    """Issue #1024: 上昇率の Cookie 保存・復元とグラフ描画。

    配当・分配金の上昇率を入れて再読み込みしても値とグラフが
    復元され、URL明示指定が保存値より優先し、空欄にすると
    保存が消えて0%へ戻ること。保存済み年間収入の表示切り替え
    でも上昇率は変わらないこと。
    """
    page.goto(app_server + "/assets")
    dividend = page.get_by_label("配当の金額")
    dividend.fill("120000")
    dividend.blur()
    distribution = page.get_by_label("分配金の金額")
    distribution.fill("60000")
    distribution.blur()
    page.get_by_label("配当の上昇率").fill("2")
    page.get_by_label("分配金の上昇率").fill("10")
    page.get_by_label("分配金の上昇率").blur()
    cookies = {c["name"]: c["value"]
               for c in page.context.cookies()}
    assert cookies.get("income-growth_dividend") == "2"
    assert cookies.get("income-growth_distribution") == "10"

    page.reload()
    expect(page.get_by_label("配当の上昇率")).to_have_value("2")
    expect(page.get_by_label("分配金の上昇率")).to_have_value("10")
    # 復元した上昇率でグラフが描かれる（2年目）
    datasets = page.evaluate(
        "() => Chart.getChart("
        "document.getElementById('income-chart'))"
        ".data.datasets.map(d => d.data[1])")
    assert datasets == [122400, 66000, 0]

    # 名前をつけて保存し、表示を切り替えても上昇率は変わらない
    page.locator("#saved-income-save-as").click()
    page.locator("#saved-income-save-as-name").fill("想定B")
    page.locator("#saved-income-save-as-submit").click()
    expect(page.locator("#saved-income-delete")).to_be_enabled()
    expect(page.get_by_label("配当の上昇率")).to_have_value("2")
    expect(page.get_by_label("分配金の上昇率")).to_have_value("10")
    page.locator("#saved-income-select").select_option("")
    expect(page.locator("#saved-income-delete")).to_be_disabled()
    expect(page.get_by_label("配当の上昇率")).to_have_value("2")

    # URL明示指定が保存値より優先し、保存値は書き換わらない
    page.goto(app_server + "/assets?dividend_growth_percent=5")
    expect(page.get_by_label("配当の上昇率")).to_have_value("5")
    expect(page.get_by_label("分配金の上昇率")).to_have_value("10")
    page.goto(app_server + "/assets")
    expect(page.get_by_label("配当の上昇率")).to_have_value("2")

    # 空欄にすると保存が消えて、再読み込みで0%へ戻る
    growth = page.get_by_label("配当の上昇率")
    growth.fill("")
    growth.blur()
    page.reload()
    expect(page.get_by_label("配当の上昇率")).to_have_value("0")
    expect(page.get_by_label("分配金の上昇率")).to_have_value("10")
