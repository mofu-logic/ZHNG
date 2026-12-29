"""Issue #832: AI相談ページの実行中表示と停止で再読み込みしないこと。

実行中は meta refresh で2秒ごとにページ全体が再読み込みされ、
画面がブレ続けていた。状態と回答の節だけをポーリングで差し替え、
停止もその場で反映する。削除後に銘柄詳細へ戻る遷移は従来どおり。
"""
import psycopg
from playwright.sync_api import expect

from helpers import dialog_danger, dialog_ok


def _seed_running(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute("DELETE FROM ai_consultations")
        row = conn.execute(
            "INSERT INTO ai_consultations(code, skill_name,"
            " skill_markdown, connection_name, model, context,"
            " request, status)"
            " VALUES ('1111', 'テストスキル', '本文', 'テスト接続',"
            " 'm1', '文脈', '要望', 'running') RETURNING id").fetchone()
        conn.commit()
    return row[0]


def test_consultation_stop_in_place(page, app_server, db_url):
    cid = _seed_running(db_url)
    page.goto(f"{app_server}/consultations/{cid}")
    expect(page.locator("#consultation-stop")).to_be_visible()
    expect(page.locator("#consultation-delete")).to_be_disabled()
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)
    # ポーリング間隔（2秒）を跨いでも再読み込みしない
    page.wait_for_timeout(2600)
    assert navs == [], navs
    expect(page.locator("#consultation-stop")).to_be_visible()

    page.locator("#consultation-stop").click()
    dialog_danger(page).click()
    dialog_ok(page).click()
    expect(page.locator("#consultation-stop")).to_have_count(0)
    expect(page.locator("#consultation-answer")).to_contain_text(
        "相談は取り消されました。")
    expect(page.locator("#consultation-delete")).to_be_enabled()
    assert navs == [], navs
