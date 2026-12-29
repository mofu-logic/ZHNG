"""Issue #832: 優待メモの編集で再読み込みしないこと。

行の部分更新（/benefit-memos/rows）に加え、画面上部の優待期限
アラート節も編集結果に追随する必要がある。アラート節は共通の
部分差し替え（refreshPageRegions）でその場更新し、ページ全体は
再読み込みしない。編集ダイアログの初期値（EDITOR）の追随も固定する。
"""
from datetime import date, timedelta

from playwright.sync_api import expect


def test_benefit_memo_edit_in_place(page, app_server):
    page.goto(app_server + "/benefit-memos")
    row = page.locator("#benefit-memos tbody tr").filter(has_text="1111")
    expect(row).to_have_count(1)
    expect(page.locator("#benefit-deadline-alerts")).to_be_hidden()
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)

    row.locator("button[data-edit-memo]").click()
    expect(page.locator("#benefit-memos-edit-title")).to_contain_text(
        "1111")
    # メモ欄は最後のテキスト入力、申込期限は期限アラート対象になる
    # 近い日付を入れる
    deadline = (date.today() + timedelta(days=3)).isoformat()
    dlg = page.locator("dialog.dlg").last
    dlg.locator("input[type='date']").nth(1).fill(deadline)
    dlg.locator("input[type='text']").last.fill("メモY")
    dlg.locator(".dlg-btns button", has_text="保存").click()

    expect(row).to_contain_text("メモY")
    expect(page.locator("#benefit-deadline-alerts")).to_be_visible()
    expect(page.locator("#benefit-deadline-alerts")).to_contain_text(
        "1111")
    assert navs == [], navs

    # 再度開いても初期値が追随する
    row.locator("button[data-edit-memo]").click()
    dlg = page.locator("dialog.dlg").last
    expect(dlg.locator("input[type='text']").last).to_have_value("メモY")
    dlg.locator(".dlg-cancel").click()
    assert navs == [], navs
