"""Issue #832: 設定画面の追加・削除・並び替えで再読み込みしないこと。

証券会社（一般タブ）とAIモデル接続・AIスキル・要望テンプレート
（AIタブ）は、書き込み後にページ全体を再読み込みしていた。
節だけを共通の部分差し替え（refreshPageRegions）でその場更新し、
並び替え後のフォーカスも移動した行に残す。AI系の保存・削除に
処理中表示が無かった点も合わせて直す。
"""
import json

from playwright.sync_api import expect

from helpers import dialog_danger, dialog_ok


def _navs(page):
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)
    return navs


def test_broker_add_move_delete_in_place(page, app_server):
    page.goto(app_server + "/settings?tab=general")
    expect(page.locator("#brokers tbody tr")).to_have_count(1)
    navs = _navs(page)

    # 追加
    page.locator("#broker-form input[name='broker_name']").fill("B証券")
    page.locator("#broker-form button[type='submit']").click()
    dialog_ok(page).click()
    expect(page.locator("#brokers tbody tr")).to_have_count(2)
    expect(page.locator(
        "#broker-form input[name='broker_name']")).to_have_value("")
    assert navs == [], navs

    # 並び替え（フォーカスが移動した行に残る）
    page.get_by_label("B証券を上へ").click()
    expect(page.locator(
        "#brokers tbody tr td:first-child").first).to_have_text("B証券")
    focused = page.evaluate(
        "document.activeElement.getAttribute('aria-label')")
    assert focused == "B証券を下へ", focused
    assert navs == [], navs

    # 削除
    page.locator("button[data-del-broker='B証券']").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.locator("#brokers tbody tr")).to_have_count(1)
    assert navs == [], navs


def test_ai_lists_add_delete_move_in_place(page, app_server):
    for name in ("接続A", "接続B"):
        r = page.request.post(
            app_server + "/api/v1/ai-connections",
            headers={"Content-Type": "application/json"},
            data=json.dumps({
                "name": name,
                "endpoint": "http://model.invalid/v1",
                "model": "model-" + name,
            }))
        assert r.status == 201, r.text()
    page.goto(app_server + "/settings?tab=ai")
    expect(page.locator("#ai-connections tbody tr")).to_have_count(2)
    navs = _navs(page)

    # モデル接続の並び替え
    page.get_by_label("接続Bを上へ").click()
    expect(page.locator(
        "#ai-connections tbody tr td:first-child").first).to_have_text(
            "接続B")
    assert navs == [], navs

    # 要望テンプレートの追加・削除
    page.locator("#ai-req-add").click()
    page.locator("#ai-req-name").fill("テンプレX")
    page.locator("#ai-req-body").fill("本文X")
    page.locator("#ai-req-save").click()
    expect(page.locator("#ai-request-templates tbody tr")).to_have_count(1)
    expect(page.locator("#ai-req-dialog")).to_be_hidden()
    page.locator("button[data-ai-req-del]").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.locator("#ai-request-templates tbody tr")).to_have_count(0)
    assert navs == [], navs

    # スキルの追加・削除
    skill_count = page.locator("#ai-skills tbody tr").count()
    page.locator("#ai-skill-add").click()
    page.locator("#ai-skill-text").fill(
        "---\nname: スキルX\ndescription: 説明X\n---\n\n本文\n")
    page.locator("#ai-skill-save").click()
    expect(page.locator("#ai-skills tbody tr")).to_have_count(skill_count + 1)
    expect(page.locator("#ai-skill-dialog")).to_be_hidden()
    page.locator("button[data-ai-skill-del]",
                 has_text="削除").last.click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.locator("#ai-skills tbody tr")).to_have_count(skill_count)
    assert navs == [], navs

    # モデル接続の削除
    page.locator("button[data-ai-conn-del]").first.click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.locator("#ai-connections tbody tr")).to_have_count(1)
    assert navs == [], navs
