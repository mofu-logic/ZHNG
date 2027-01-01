"""Issue #832: 購入候補の登録・編集・削除で再読み込みしないこと。

行の部分更新（/stocks/candidates/rows）の仕組みがありながら、書き込み後は
ページ全体を再読み込みしていた。再読み込みは画面切り替えの
クロスフェードとスクロールの跳びでブレて見えるため、その場で
行だけ差し替える。登録後のフォーム初期化、編集ダイアログの初期値
（EDITOR）の追随、件数表示も合わせて固定する。
"""
import psycopg
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_ok


def test_candidates_add_edit_delete_in_place(page, app_server, db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code) VALUES ('1111'), ('2222')"
            " ON CONFLICT(code) DO NOTHING")
        # スクロール位置を測れる高さにするためのダミー行
        for i in range(25):
            conn.execute(
                "INSERT INTO candidates(code) VALUES (%s)"
                " ON CONFLICT(code) DO NOTHING", (f"9{i:03d}",))
        conn.commit()
    page.set_viewport_size({"width": 1280, "height": 600})
    page.goto(app_server + "/candidates")
    expect(page.locator("#candidates tbody tr")).to_have_count(27)
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)

    # 登録: その場で行が増え、フォームは初期状態に戻る
    page.locator("#candidate-code").fill("4444")
    expect(page.locator("#candidate-submit")).to_be_enabled()
    page.locator("#candidate-submit").click()
    dialog_ok(page).click()
    expect(page.locator("#candidates tbody tr")).to_have_count(28)
    expect(page.locator("#cand-count")).to_have_text("データ数：28件")
    expect(page.locator("#candidate-code")).to_have_value("")
    expect(page.locator("#candidate-submit")).to_be_disabled()
    assert navs == [], navs

    # 編集: その場でメモが反映され、再度開いても初期値が追随する
    row = page.locator("#candidates tbody tr").filter(has_text="4444")
    row.locator("button[data-edit-candidate]").click()
    expect(page.locator("#candidates-edit-title")).to_contain_text("4444")
    page.locator("dialog.dlg textarea").last.fill("メモX")
    page.locator("dialog.dlg .dlg-btns button",
                 has_text="保存").click()
    expect(row).to_contain_text("メモX")
    row.locator("button[data-edit-candidate]").click()
    expect(page.locator("dialog.dlg textarea").last).to_have_value("メモX")
    page.locator("dialog.dlg .dlg-cancel").last.click()
    assert navs == [], navs

    # 削除: スクロール位置を保ったまま行だけ減る
    row = page.locator("#candidates tbody tr").filter(has_text="1111")
    row.locator("button[data-del-candidate]").scroll_into_view_if_needed()
    page.wait_for_timeout(200)
    scroll_before = page.evaluate("window.scrollY")
    row.locator("button[data-del-candidate]").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.locator("#candidates tbody tr")).to_have_count(27)
    expect(page.locator("#cand-count")).to_have_text("データ数：27件")
    assert navs == [], navs
    scroll_after = page.evaluate("window.scrollY")
    assert abs(scroll_after - scroll_before) <= 1, (
        scroll_before, scroll_after)
