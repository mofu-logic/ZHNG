"""Issue #1035: 保有株のニュース取得操作の移設の操作スモーク。

データ更新画面に説明文・使用するAI・取得ボタンがあり、サマリーには
「前回の実行」以降の結果だけがあって取得操作が無いことを実ブラウザで
固定する。取得の実行そのものは test_ir_elapsed_origin_819.py が担う。
"""
import psycopg
from playwright.sync_api import expect


def _seed(db_url):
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
            " finished_at, done_count, total_count) VALUES"
            " ('succeeded', now() - interval '1 hour', now(), 1, 1)"
            " RETURNING id").fetchone()
        conn.execute(
            "INSERT INTO ai_ir_check_items(run_id, code, name, impact,"
            " summary, content) VALUES (%s, '1111', 'テスト電気',"
            " '中', '増配の発表', '配当を増額した。')", (row[0],))
        conn.commit()


def test_ir_controls_on_data_results_on_summary(page, app_server, db_url):
    _seed(db_url)

    page.goto(f"{app_server}/data")
    expect(page.locator("h2", has_text="保有株のニュース")).to_be_visible()
    expect(page.get_by_text(
        "所有銘柄の公式IRで直近1日（今日と前日）に発表された、"
        "インパクトのある発表を表示します。"
        "モデルを起動してから取得ボタンを押してください。")
    ).to_be_visible()
    expect(page.locator("#ir-check-connection")).to_be_enabled()
    expect(page.locator("#ir-check-btn")).to_be_enabled()
    expect(page.locator("#ir-check-btn")).to_have_text(
        "保有株のニュースを取得する")

    page.goto(f"{app_server}/summary")
    expect(page.locator("h2", has_text="保有株のニュース")).to_be_visible()
    expect(page.locator("#ir-check-results")).to_contain_text(
        "前回の実行：")
    expect(page.locator("#ir-check-results")).to_contain_text("増配の発表")
    assert page.locator("#ir-check-btn").count() == 0
    assert page.locator("#ir-check-connection").count() == 0
    assert "モデルを起動してから取得ボタンを押してください" \
        not in page.content()
