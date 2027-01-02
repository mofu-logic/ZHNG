"""AIモデル接続の並び替え操作スモークテスト（Issue #763）。

設定画面（AIタブ）で↑↓を実際に押し、保存されて再表示後も並びが
保たれること、先頭の↑・末尾の↓が押せないこと、フォーカスが
移動した行に残ること、AIを選ぶ画面（AIスクリーニング・保有株の
ニュース）の選択肢順と初期選択へ反映されることを実ブラウザで
固定する。
"""

import json

import psycopg
from playwright.sync_api import expect


def _row_names(page):
    return page.locator(
        "#ai-connections tbody tr td:first-child").all_inner_texts()


def _create(page, app_server, name):
    r = page.request.post(
        app_server + "/api/v1/ai-connections",
        headers={"Content-Type": "application/json"},
        data=json.dumps({
            "name": name,
            "endpoint": "http://model.invalid/v1",
            "model": "model-" + name,
            "tools_enabled": True,
        }))
    assert r.status == 201, r.text()


def test_ai_connection_reorder_up_down(page, app_server, db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute("DELETE FROM ai_connections")
        conn.commit()
    for name in ("接続A", "接続B", "接続C"):
        _create(page, app_server, name)

    page.goto(app_server + "/settings?tab=ai")
    expect(page.locator("#ai-connections tbody tr")).to_have_count(3)
    expect(page.locator("#ai-connections tbody tr td:first-child")).to_have_text(["接続A", "接続B", "接続C"])
    # 操作列のボタンは右端に寄り、編集／削除／↑／↓の順に並ぶ
    buttons = page.locator("#ai-connections tbody tr").first.locator("button")
    assert buttons.all_inner_texts() == ["編集", "削除", "↑", "↓"]
    boxes = [buttons.nth(i).bounding_box() for i in range(4)]
    assert [b["x"] for b in boxes] == sorted(b["x"] for b in boxes)
    table_box = page.locator("#ai-connections").bounding_box()
    right_gap = (table_box["x"] + table_box["width"]) - (
        boxes[-1]["x"] + boxes[-1]["width"])
    assert 0 <= right_gap <= 8, right_gap
    expect(page.get_by_label("接続Aを上へ")).to_be_disabled()
    expect(page.get_by_label("接続Cを下へ")).to_be_disabled()
    expect(page.get_by_label("接続Cを上へ")).to_be_enabled()

    with page.expect_response(
            lambda r: "/move" in r.url and r.request.method == "POST"):
        page.get_by_label("接続Cを上へ").click()
    expect(page.locator("#ai-connections tbody tr")).to_have_count(3)
    expect(page.locator("#ai-connections tbody tr td:first-child")).to_have_text(["接続A", "接続C", "接続B"])
    # フォーカスは移動した行の同じ向きのボタンに残る
    expect(page.get_by_label("接続Cを上へ")).to_be_focused()

    with page.expect_response(
            lambda r: "/move" in r.url and r.request.method == "POST"):
        page.get_by_label("接続Cを上へ").click()
    expect(page.locator("#ai-connections tbody tr")).to_have_count(3)
    expect(page.locator("#ai-connections tbody tr td:first-child")).to_have_text(["接続C", "接続A", "接続B"])
    expect(page.get_by_label("接続Cを上へ")).to_be_disabled()
    # 端で押せなくなったら反対向きのボタンへフォーカスが移る
    expect(page.get_by_label("接続Cを下へ")).to_be_focused()

    page.reload()
    expect(page.locator("#ai-connections tbody tr")).to_have_count(3)
    expect(page.locator("#ai-connections tbody tr td:first-child")).to_have_text(["接続C", "接続A", "接続B"])
    expect(page.get_by_label("接続Bを下へ")).to_be_disabled()

    # AIスクリーニングの選択肢順と初期選択（先頭）へ反映される
    page.goto(app_server + "/ai-screening")
    screening_select = page.locator("label", has_text="使用するAI").locator(
        "select")
    options = screening_select.locator("option").all_inner_texts()
    assert [o.split("（")[0] for o in options] == ["接続C", "接続A", "接続B"]
    selected = screening_select.evaluate(
        "el => el.options[el.selectedIndex].textContent")
    assert selected.startswith("接続C"), selected

    # 保有株のニュースの選択肢順と初期選択（tools有効な先頭）へも反映
    # （取得操作はデータ更新画面、#1035）
    page.goto(app_server + "/data")
    ir_select = page.locator("#ir-check-connection")
    options = ir_select.locator("option").all_inner_texts()
    assert [o.split("（")[0] for o in options] == ["接続C", "接続A", "接続B"]
    selected = ir_select.evaluate(
        "el => el.options[el.selectedIndex].textContent")
    assert selected.startswith("接続C"), selected
