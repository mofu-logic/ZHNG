"""Issue #860: 資産推移グラフ画面の操作スモーク。

組み合わせの追加・切替・名前変更・削除、「グラフに表示」の
チェック、前提変更での描き直り、保存済み選択の反映と、削除済み
保存へのフォールバック（知らせ表示）を実ブラウザで通す。
"""
from playwright.sync_api import expect

from helpers import dialog_ok, dialog_title


def test_asset_trend_graph_flow(page, app_server):
    # 保存済み資産を用意してから開く。
    created = page.request.post(
        app_server + "/api/v1/saved-asset-states",
        data={
            "name": "退職時",
            "items": [{
                "category": "investing", "kind": "stock",
                "name": "株", "amount_yen": 40_000_000,
                "monthly_contribution_yen": None,
            }],
        })
    assert created.ok, created.text()
    asset_id = created.json()["id"]

    page.goto(app_server + "/asset-trend-graph")
    switch = page.locator("#combo-switch")
    expect(switch.locator("option")).to_have_count(2)
    expect(switch.locator("option:checked")).to_have_text(
        "組み合わせ1")
    expect(page.locator("#kpi-area")).to_contain_text("開始時総資産")
    expect(page.locator("#kpi-area")).to_contain_text("資産が尽きる年齢")
    expect(page.locator("#yearly-table tbody tr")).to_have_count(10)
    expect(page.locator("#legend")).to_contain_text("組み合わせ2")
    # 「試算の前提」見出しは残り、横の説明文は無い（Issue #878）。
    expect(page.get_by_role(
        "heading", name="試算の前提", exact=True)).to_be_visible()
    expect(page.locator("body")).not_to_contain_text(
        "編集中の組み合わせだけの前提です")

    # 追加は編集中の複製で、追加したものが編集中になる。
    page.get_by_role("button", name="＋ 組み合わせを追加").click()
    expect(switch.locator("option")).to_have_count(3)
    expect(switch.locator("option:checked")).to_have_text(
        "組み合わせ3")
    name = page.locator("#combo-name")
    name.fill("高利回り")
    name.blur()
    expect(switch.locator("option:checked")).to_have_text("高利回り")

    # リストボックスで編集対象を切り替える。
    switch.select_option(label="組み合わせ1")
    expect(name).to_have_value("組み合わせ1")

    # 「グラフに表示」のチェックで重ね描きを外す・戻す。
    visible2 = page.get_by_label("組み合わせ2をグラフに表示")
    visible2.uncheck()
    expect(page.locator("#legend")).not_to_contain_text("組み合わせ2")
    visible2.check()
    expect(page.locator("#legend")).to_contain_text("組み合わせ2")

    # 前提を変えるとその場で描き直り、再読み込み後も残る。
    yield_main = page.locator("#edit-yield-main")
    yield_main.fill("5")
    yield_main.blur()
    expect(page.locator("#legend")).to_contain_text(
        "運用利回り 年率5.0%")
    page.reload()
    expect(page.locator("#edit-yield-main")).to_have_value("5")
    expect(page.locator("#legend")).to_contain_text(
        "運用利回り 年率5.0%")

    # 前提ラベル3件（#871）はラベル名で引けて、入力が保存される。
    for label, value in (
            ("生活費・住居費・個別費用の上昇率", "2"),
            ("税・社会保険の上昇率", "1"),
            ("確定拠出年金・iDeCoの掛け金の終了年齢", "62")):
        field = page.get_by_label(label, exact=True)
        field.fill(value)
        with page.expect_response(
                lambda r: "/api/v1/asset-trend-combinations/"
                in r.url and r.request.method == "PUT"):
            field.blur()
    page.reload()
    expect(page.get_by_label(
        "生活費・住居費・個別費用の上昇率", exact=True)
    ).to_have_value("2")
    expect(page.get_by_label(
        "税・社会保険の上昇率", exact=True)).to_have_value("1")
    expect(page.get_by_label(
        "確定拠出年金・iDeCoの掛け金の終了年齢", exact=True)
    ).to_have_value("62")

    # 保存済み資産を選ぶと開始時総資産に反映される。
    page.locator("#edit-asset").select_option(label="退職時")
    expect(page.locator("#kpi-area")).to_contain_text("4,000万円")

    # 削除済みの保存を選んでいたら「現在の資産」に戻して知らせる。
    deleted = page.request.delete(
        app_server + f"/api/v1/saved-asset-states/{asset_id}")
    assert deleted.ok, deleted.text()
    page.reload()
    expect(page.locator("#trend-notices")).to_contain_text(
        "現在の資産")
    expect(page.locator("#edit-asset option:checked")).to_have_text(
        "現在の資産")

    # 組み合わせの削除は確認→結果の型で通る。
    page.locator("#combo-switch").select_option(label="高利回り")
    page.get_by_role(
        "button", name="この組み合わせを削除").click()
    expect(dialog_title(page)).to_have_text(
        "組み合わせを削除しますか？")
    dialog_ok(page).click()
    expect(dialog_title(page)).to_have_text("削除しました")
    dialog_ok(page).click()
    expect(page.locator("#combo-switch option")).to_have_count(2)
