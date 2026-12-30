"""Issue #887: 公的年金の繰上げ・繰下げ調整の操作スモーク。

実ブラウザで、受給開始年齢を変えると年次表の公的年金収入が
月当たりの調整率（繰上げ1か月あたり0.4%減・繰下げ1か月
あたり0.7%増）で変わることを確認する。
"""
from playwright.sync_api import expect


def _pension_cell(page, age):
    row = page.locator("#yearly-table tbody tr").filter(
        has_text=f"{age}歳（")
    return row.locator("td").nth(2)


def test_pension_start_age_changes_table_income(page, app_server):
    # 65歳時点の受給見込額を月額15万円にする。
    page.goto(app_server + "/assets")
    amount = page.get_by_label(
        "公的年金の65歳時点の受給見込額（円／月）")
    amount.fill("150000")
    amount.blur()
    expect(page.locator(".toast")).to_have_text("保存しました")
    row = page.locator("tr[data-kind='public_pension']")
    expect(row.locator("[data-pension-annual]")).to_have_text(
        "65歳時点の受給見込額：年額換算 "
        "1,800,000円／年（180万円／年）（小計に含めません）")

    page.goto(app_server + "/asset-trend-graph")
    expect(page.locator("body")).to_contain_text(
        "繰上げは1か月あたり0.4%減額")
    expect(page.locator("body")).to_contain_text(
        "繰下げは1か月あたり0.7%増額")
    # 既定の65歳開始は調整なし（180万円）。
    expect(_pension_cell(page, 60)).to_have_text("—")
    expect(_pension_cell(page, 65)).to_have_text("180万円")

    # 60歳開始は60か月早いため24%減（76%で136.8万円→137万円）。
    age_field = page.get_by_label(
        "公的年金の受給開始年齢", exact=True)
    age_field.fill("60")
    with page.expect_response(
            lambda r: "/api/v1/asset-trend-graph/preview"
            in r.url and r.request.method == "POST"):
        age_field.blur()
    expect(_pension_cell(page, 60)).to_have_text("137万円")
    expect(_pension_cell(page, 65)).to_have_text("137万円")

    # 75歳開始は120か月遅いため84%増（184%で331.2万円→331万円）。
    age_field.fill("75")
    with page.expect_response(
            lambda r: "/api/v1/asset-trend-graph/preview"
            in r.url and r.request.method == "POST"):
        age_field.blur()
    expect(_pension_cell(page, 70)).to_have_text("—")
    expect(_pension_cell(page, 75)).to_have_text("331万円")

    # 下書きを上書き保存してから再読み込みしても残る（#880）。
    save = page.get_by_role("button", name="上書き保存")
    expect(save).to_be_enabled()
    save.click()
    expect(page.locator("#combo-dirty")).to_be_hidden()
    page.reload()
    expect(page.get_by_label(
        "公的年金の受給開始年齢", exact=True)).to_have_value("75")
    expect(_pension_cell(page, 75)).to_have_text("331万円")
