"""Issue #832: 保有株のニュース完了時に再読み込みしないこと。

取得操作はデータ更新画面にあり（Issue #1035）、完了を検知したら
再読み込みせず実行中表示を消して取得ボタンとAI選択を戻す。
ページ全体の再読み込みは画面がブレて見える。結果はサマリー画面の
「保有株のニュース」節に表示され、サマリーに取得操作は無い。
"""
import json

import psycopg
from playwright.sync_api import expect


def _seed_running(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute("DELETE FROM ai_ir_check_items")
        conn.execute("DELETE FROM ai_ir_check_runs")
        conn.execute("DELETE FROM ai_connections")
        conn.execute(
            "INSERT INTO ai_connections(name, endpoint, model,"
            " tools_enabled) VALUES"
            " ('テスト接続', 'https://ai.example.test/v1', 'm1', true)")
        row = conn.execute(
            "INSERT INTO ai_ir_check_runs(status, started_at,"
            " done_count, total_count)"
            " VALUES ('running', now(), 0, 1) RETURNING id").fetchone()
        conn.execute(
            "INSERT INTO ai_ir_check_items(run_id, code, name, impact,"
            " summary, content) VALUES (%s, '1111', 'テスト電気',"
            " '中', '完了後のサマリ', '完了後の内容')", (row[0],))
        conn.commit()
    return row[0]


def test_ir_check_completion_in_place(page, app_server, db_url):
    run_id = _seed_running(db_url)

    def latest_handler(route):
        # 完了した状態にしてから完了を返す。
        with psycopg.connect(db_url) as conn:
            conn.execute(
                "UPDATE ai_ir_check_runs SET status='succeeded',"
                " finished_at=now(), done_count=1 WHERE id=%s",
                (run_id,))
            conn.commit()
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({
                "id": run_id, "status": "succeeded", "error": None,
                "total_count": 1, "done_count": 1,
                "started_at_text": None, "items": [], "failures": [],
            }))

    page.route("**/api/v1/ir-checks/latest", latest_handler)
    page.goto(f"{app_server}/data")
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)
    expect(page.locator("#ir-check-status")).not_to_contain_text(
        "取得中です")
    expect(page.locator("#ir-check-btn")).to_be_enabled()
    expect(page.locator("#ir-check-connection")).to_be_enabled()
    assert navs == [], navs

    # 結果はサマリーに表示され、サマリーに取得操作は無い（#1035）
    page.goto(f"{app_server}/summary")
    expect(page.locator("#ir-check-results")).to_contain_text(
        "完了後のサマリ")
    expect(page.locator("#ir-check-results")).to_contain_text(
        "前回の実行：")
    assert page.locator("#ir-check-btn").count() == 0
    assert page.locator("#ir-check-connection").count() == 0
