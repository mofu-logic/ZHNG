"""Issue #860/#880: 資産推移グラフ画面の操作スモーク。

組み合わせの追加（名前入力ダイアログ）・切替（破棄確認）・
名前変更・前提変更は下書きでプレビューし、上書き保存で確定する。
削除は隣へ移る。「グラフに表示」のチェック、保存済み選択の反映と
削除済み保存へのフォールバックを実ブラウザで通す。
"""
from playwright.sync_api import expect

from helpers import dialog_cancel, dialog_message, dialog_ok, dialog_title


def _overwrite(page):
    btn = page.get_by_role("button", name="上書き保存")
    expect(btn).to_be_enabled()
    btn.click()
    expect(page.locator("#combo-dirty")).to_be_hidden()
    expect(btn).to_be_disabled()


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
    expect(page.get_by_role(
        "button", name="上書き保存")).to_be_disabled()
    # 属性行（#893）では「試算の前提」見出しは無く、
    # 属性見出しで分ける。横の説明文も無い（#878）。
    expect(page.get_by_role(
        "heading", name="試算の前提", exact=True)).to_have_count(0)
    expect(page.locator(".attr-head")).to_have_count(5)
    expect(page.locator("body")).not_to_contain_text(
        "編集中の組み合わせだけの前提です")

    # 追加は名前入力ダイアログ（初期値は重ならない自動名）。
    # 重複名はダイアログ内で止まる。
    page.get_by_role("button", name="名前をつけて追加").click()
    add_name = page.locator("#add-combo-name")
    expect(add_name).to_have_value("組み合わせ3")
    add_name.fill("組み合わせ1")
    page.locator("#add-combo-submit").click()
    expect(page.locator("#add-combo-error")).to_contain_text(
        "すでに使われています")
    add_name.fill("組み合わせ3")
    page.locator("#add-combo-submit").click()
    expect(page.locator(".toast").last).to_contain_text(
        "「組み合わせ3」を追加しました")
    expect(switch.locator("option")).to_have_count(3)
    expect(switch.locator("option:checked")).to_have_text(
        "組み合わせ3")
    name = page.locator("#combo-name")
    expect(name).to_be_focused()

    # 名前変更は下書きで、重複は画面内エラーで戻る。
    name.fill("組み合わせ1")
    name.blur()
    expect(page.locator("#trend-error")).to_contain_text(
        "すでに使われています")
    expect(name).to_have_value("組み合わせ3")
    name.fill("高利回り")
    name.blur()
    expect(page.locator("#combo-dirty")).to_be_visible()
    expect(page.locator("#trend-unsaved")).to_contain_text(
        "「組み合わせ3」に未保存の変更があります")
    expect(switch.locator("option:checked")).to_have_text(
        "組み合わせ3")
    _overwrite(page)
    expect(page.locator(".toast").last).to_contain_text(
        "「高利回り」を上書き保存しました")
    expect(switch.locator("option:checked")).to_have_text("高利回り")

    # 未保存のまま切り替えると破棄確認。キャンセルで元に戻る。
    yield_main = page.locator("#edit-yield-main")
    yield_main.fill("9")
    yield_main.blur()
    expect(page.locator("#legend")).to_contain_text(
        "運用利回り 年率9.0%")
    switch.select_option(label="組み合わせ1")
    expect(dialog_title(page)).to_have_text("未保存の変更があります")
    expect(dialog_message(page)).to_contain_text(
        "「高利回り」の未保存の変更を破棄して切り替えますか？")
    dialog_cancel(page).click()
    expect(switch.locator("option:checked")).to_have_text("高利回り")
    expect(yield_main).to_have_value("9")
    switch.select_option(label="組み合わせ1")
    dialog_ok(page).click()
    expect(name).to_have_value("組み合わせ1")
    expect(page.locator("#combo-dirty")).to_be_hidden()

    # 「グラフに表示」のチェックで重ね描きを外す・戻す。
    # 編集中でない組み合わせは即時保存される。
    visible2 = page.get_by_label("組み合わせ2をグラフに表示")
    visible2.uncheck()
    expect(page.locator("#legend")).not_to_contain_text("組み合わせ2")
    page.reload()
    expect(page.locator("#legend")).not_to_contain_text("組み合わせ2")
    page.get_by_label("組み合わせ2をグラフに表示").check()
    expect(page.locator("#legend")).to_contain_text("組み合わせ2")

    # 前提変更はプレビューで、再読み込みでは保存されていない。
    # 上書き保存して初めて残る。
    yield_main = page.locator("#edit-yield-main")
    yield_main.fill("5")
    yield_main.blur()
    expect(page.locator("#legend")).to_contain_text(
        "運用利回り 年率5.0%")
    page.reload()
    expect(page.locator("#edit-yield-main")).to_have_value("3")
    page.locator("#edit-yield-main").fill("5")
    page.locator("#edit-yield-main").blur()
    expect(page.locator("#legend")).to_contain_text(
        "運用利回り 年率5.0%")
    _overwrite(page)
    page.reload()
    expect(page.locator("#edit-yield-main")).to_have_value("5")
    expect(page.locator("#legend")).to_contain_text(
        "運用利回り 年率5.0%")

    # 前提ラベル3件（#871、#893で短縮）はラベル名で引けて、下書きになる。
    for label, value in (
            ("生活・住居・個別費用の上昇率", "2"),
            ("税・社会保険の上昇率", "1"),
            ("確定拠出・iDeCo終了年齢", "62")):
        field = page.get_by_label(label, exact=True)
        field.fill(value)
        with page.expect_response(
                lambda r: "/api/v1/asset-trend-graph/preview"
                in r.url and r.request.method == "POST"):
            field.blur()
    _overwrite(page)
    page.reload()
    expect(page.get_by_label(
        "生活・住居・個別費用の上昇率", exact=True)
    ).to_have_value("2")
    expect(page.get_by_label(
        "税・社会保険の上昇率", exact=True)).to_have_value("1")
    expect(page.get_by_label(
        "確定拠出・iDeCo終了年齢", exact=True)
    ).to_have_value("62")

    # 範囲外の数値は画面内エラーで入力前に戻り、下書きは壊れない。
    yield_main = page.locator("#edit-yield-main")
    yield_main.fill("99")
    yield_main.blur()
    expect(page.locator("#trend-error")).to_contain_text(
        "入力前の値に戻しました")
    expect(yield_main).to_have_value("5")
    expect(page.locator("#combo-dirty")).to_be_hidden()

    # 保存済み資産を選ぶと下書きプレビューに反映され、
    # 上書き保存で確定する。
    page.locator("#edit-asset").select_option(label="退職時")
    expect(page.locator("#kpi-area")).to_contain_text("4,000万円")
    _overwrite(page)

    # 削除済みの保存を選んでいたら「現在の資産」に戻して知らせる。
    deleted = page.request.delete(
        app_server + f"/api/v1/saved-asset-states/{asset_id}")
    assert deleted.ok, deleted.text()
    page.reload()
    expect(page.locator("#trend-notices")).to_contain_text(
        "現在の資産")
    expect(page.locator("#edit-asset option:checked")).to_have_text(
        "現在の資産")

    # 組み合わせの削除は確認→結果の型で、隣へ移りリストへ
    # フォーカスする。
    page.locator("#combo-switch").select_option(label="高利回り")
    expect(page.locator("#combo-name")).to_have_value("高利回り")
    page.get_by_role("button", name="削除", exact=True).click()
    expect(dialog_title(page)).to_have_text("組み合わせの削除")
    expect(dialog_message(page)).to_contain_text(
        "削除すると戻せません。グラフと年次推移表からも消えます")
    dialog_ok(page).click()
    expect(dialog_title(page)).to_have_text("削除しました")
    dialog_ok(page).click()
    expect(page.locator("#combo-switch option")).to_have_count(2)
    expect(page.locator("#combo-switch option:checked")).to_have_text(
        "組み合わせ2")
    expect(page.locator("#combo-switch")).to_be_focused()


def test_asset_trend_draft_add_from_draft_and_max(page, app_server):
    page.goto(app_server + "/asset-trend-graph")
    switch = page.locator("#combo-switch")
    expect(switch.locator("option")).to_have_count(2)

    # 未保存の下書きがある状態で追加すると下書き内容が複製され、
    # 元の保存済みは変わらず下書きは解消する。
    yield_main = page.locator("#edit-yield-main")
    yield_main.fill("7")
    yield_main.blur()
    expect(page.locator("#combo-dirty")).to_be_visible()
    page.get_by_role("button", name="名前をつけて追加").click()
    page.locator("#add-combo-name").fill("下書き複製")
    page.locator("#add-combo-submit").click()
    expect(switch.locator("option:checked")).to_have_text("下書き複製")
    expect(page.locator("#edit-yield-main")).to_have_value("7")
    expect(page.locator("#combo-dirty")).to_be_hidden()
    switch.select_option(label="組み合わせ1")
    expect(page.locator("#edit-yield-main")).to_have_value("3")

    # 全部非表示にはできない（編集中の下書きでも止まる）。
    page.get_by_label("組み合わせ2をグラフに表示").uncheck()
    page.get_by_label("下書き複製をグラフに表示").uncheck()
    expect(page.locator("#legend")).to_contain_text("組み合わせ1")
    # 全部非表示は止まってチェックが戻るため click で操作する。
    page.get_by_label("組み合わせ1をグラフに表示").click()
    expect(page.locator("#trend-error")).to_contain_text(
        "すべての組み合わせを非表示にはできません")
    expect(page.get_by_label(
        "組み合わせ1をグラフに表示")).to_be_checked()
    expect(page.locator("#combo-dirty")).to_be_hidden()

    # 最大5つでは追加ボタンが無効表示になる。
    for _ in range(2):
        page.get_by_role("button", name="名前をつけて追加").click()
        page.locator("#add-combo-submit").click()
        expect(page.locator("#combo-name")).to_be_focused()
    expect(switch.locator("option")).to_have_count(5)
    add_btn = page.get_by_role(
        "button", name="名前をつけて追加（最大5つ）")
    expect(add_btn).to_be_disabled()
