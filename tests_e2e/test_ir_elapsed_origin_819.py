"""Issue #819: 保有株のニュースの経過表示（押した時点起点）の実測。

開始リクエストへの応答をブラウザ側で止めた状態で、
- 押した直後に実行中表示（スピナー＋取得中＋経過カウント）が
  その場で出て、経過が押した時点から進むこと
- 応答が返っても再読み込みせず実行中表示が続き、起点が押した
  時点のまま連続し、進捗がポーリングで入ること
- 開始に失敗すると実行中表示が消え、既存のエラー表示で知らせ、
  ボタンが戻ること
を固定する。実AI・実ネットワークには依存しない（応答を止める）。
"""
import json
import re
import time

import psycopg
from playwright.sync_api import expect


def _seed_connection(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute("DELETE FROM ai_ir_check_items")
        conn.execute("DELETE FROM ai_ir_check_runs")
        conn.execute("DELETE FROM ai_connections")
        conn.execute(
            "INSERT INTO ai_connections(name, endpoint, model,"
            " tools_enabled) VALUES"
            " ('テスト接続', 'https://ai.example.test/v1', 'm1', true)")
        conn.commit()


def _open_summary(page, app_server, db_url):
    _seed_connection(db_url)
    page.goto(f"{app_server}/summary")
    expect(page.locator("#ir-check-btn")).to_be_enabled()


def _hold_start_request(page):
    held = {}

    def handler(route):
        held["route"] = route

    page.route("**/api/v1/ir-checks", handler)
    return held


def test_running_status_at_press_then_continues(page, app_server, db_url):
    _open_summary(page, app_server, db_url)
    held = _hold_start_request(page)

    pressed_ms = time.time() * 1000
    page.locator("#ir-check-btn").click()

    # 応答が返る前に、その場で実行中表示が出る
    status = page.locator("#ir-check-status")
    expect(status).to_contain_text("保有株のニュースを取得中です")
    expect(status.locator(".running-status .spinner")).to_have_count(1)
    clock = status.locator(".elapsed-clock")
    start_ms = int(clock.get_attribute("data-elapsed-start"))
    assert pressed_ms - 1000 <= start_ms <= pressed_ms + 5000, (
        f"経過起点 {start_ms} が押した時点 {pressed_ms:.0f} から"
        "ずれています")
    expect(clock).to_have_text(re.compile(r"経過 0:0\d"))
    expect(page.locator("#ir-check-btn")).to_be_disabled()
    expect(page.locator("#ir-check-connection")).to_be_disabled()

    # 経過カウントが進む
    expect(clock).to_have_text(re.compile(r"経過 0:0[1-9]"),
                                timeout=5000)

    # 応答が返っても再読み込みせず、起点は押した時点のまま。
    # 進捗はポーリングで入る。
    def latest_handler(route):
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({
                "id": 1, "status": "running", "error": None,
                "total_count": 3, "done_count": 1,
                "started_at_text": None, "items": [], "failures": [],
            }))

    page.route("**/api/v1/ir-checks/latest", latest_handler)
    held["route"].fulfill(
        status=201, content_type="application/json",
        body=json.dumps({"id": 1, "status": "running"}))

    expect(page.locator("#ir-check-progress")).to_have_text(
        "1／3銘柄 完了")
    expect(status).to_contain_text("保有株のニュースを取得中です")
    assert int(clock.get_attribute("data-elapsed-start")) == start_ms, (
        "開始後の経過起点が押した時点から戻っています")
    expect(page.locator("#ir-check-btn")).to_be_disabled()


def test_failed_start_removes_running_status(page, app_server, db_url):
    _open_summary(page, app_server, db_url)
    held = _hold_start_request(page)

    page.locator("#ir-check-btn").click()
    expect(page.locator("#ir-check-status")).to_contain_text(
        "保有株のニュースを取得中です")

    held["route"].fulfill(
        status=409, content_type="application/json",
        body=json.dumps(
            {"detail": "開始できませんでした（テスト）"},
            ensure_ascii=False))

    expect(page.locator("#ir-check-status")).not_to_contain_text(
        "取得中です")
    error = page.locator("#ir-check-error")
    expect(error).to_contain_text("開始できませんでした（テスト）")
    expect(page.locator("#ir-check-btn")).to_be_enabled()
    expect(page.locator("#ir-check-connection")).to_be_enabled()
