"""AI相談の開始時表示（2026-12-19、ろじさん決定）の実測。

開始リクエストへの応答をブラウザ側で止めた状態で、
- 押した直後に「開始しました」旨のダイアログが出ること
- 履歴表の先頭に仮の行（スピナー＋「データ準備中」＋経過カウント）が
  出て、経過が押した時点から進むこと
- 応答が返ると仮の行が本物の行（「回答作成中」）に差し替わり、
  経過の起点が押した時点のまま連続すること（サーバ側の起点が
  後ろでも戻らない）
- 開始に失敗すると仮の行が消え、既存のエラー表示で知らせること
  （履歴が空だった場合は空の表示へ戻る）
を固定する。サーバの文脈組み立ては実物を使わず、応答を止めることで
「10数秒待つ」状況を再現する（実ネットワーク・実AIには依存しない）。
"""

import json
import re
import time

import psycopg
from playwright.sync_api import expect

from helpers import dialog_message, dialog_ok

CODE = "1111"  # conftest のシードで保有ありの銘柄
CONSULT_ID = 987654


def _seed_ai(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute("DELETE FROM ai_consultations")
        conn.execute("DELETE FROM ai_connections")
        conn.execute("DELETE FROM ai_skills")
        conn.execute(
            "INSERT INTO ai_connections(name, endpoint, model)"
            " VALUES ('テスト接続', 'https://ai.example.test/v1', 'm1')")
        conn.execute(
            "INSERT INTO ai_skills(markdown) VALUES (%s)",
            ("---\nname: テストスキル\ndescription: 説明文\n---\n\n本文\n",))
        conn.commit()


def _hold_start_request(page):
    """開始リクエストを止め、後から応答できる形で保持する。"""
    held = {}

    def handler(route):
        held["route"] = route

    page.route("**/api/v1/ai-consultations", handler)
    return held


def _open_detail(page, app_server, db_url):
    _seed_ai(db_url)
    page.goto(f"{app_server}/stocks/{CODE}")
    expect(page.locator("#ai-consult-form")).to_be_visible()
    expect(page.locator("#ai-consult-history-wrap")).to_contain_text(
        "相談履歴はまだありません。")


def _provisional_row(page):
    return page.locator("#ai-consult-history tbody tr").first


def _elapsed_start(row):
    clock = row.locator(".elapsed-clock")
    return int(clock.get_attribute("data-elapsed-start"))


def test_provisional_row_and_dialog_then_replaced(page, app_server, db_url):
    _open_detail(page, app_server, db_url)
    held = _hold_start_request(page)

    pressed_ms = time.time() * 1000
    page.locator("#ai-consult-form button[type=submit]").click()

    # 応答が返る前にダイアログと仮の行が出る
    expect(dialog_message(page)).to_contain_text("開始しました")
    row = _provisional_row(page)
    expect(row).to_contain_text("データ準備中")
    expect(row).to_contain_text("テストスキル")
    expect(row).to_contain_text("m1")
    expect(row.locator(".running-status .spinner")).to_have_count(1)
    start_ms = _elapsed_start(row)
    assert pressed_ms - 1000 <= start_ms <= pressed_ms + 5000, (
        f"仮の行の経過起点 {start_ms} が押した時点 {pressed_ms:.0f} "
        "からずれています")
    expect(row.locator(".elapsed-clock")).to_have_text(
        re.compile(r"経過 0:0\d"))

    # 経過カウントが進む
    dialog_ok(page).click()
    expect(row.locator(".elapsed-clock")).to_have_text(
        re.compile(r"経過 0:0[1-9]"), timeout=5000)

    # 応答が返ると本物の行に差し替わる。サーバ側の起点が後ろでも、
    # 経過の起点は押した時点のまま連続する。
    server_start_ms = start_ms + 60_000

    def rows_handler(route):
        route.fulfill(
            status=200, content_type="text/html; charset=utf-8",
            body=(
                '<div class="tblwrap" id="ai-history-inner"'
                ' data-running="true">'
                '<table id="ai-consult-history">'
                "<thead><tr><th>日時</th><th>スキル</th><th>モデル</th>"
                "<th>状態</th><th></th></tr></thead><tbody>"
                f'<tr data-consultation-id="{CONSULT_ID}">'
                '<td class="date">2026-12-19 19:00</td>'
                "<td>テストスキル</td><td>m1</td>"
                '<td><span class="running-status">'
                '<span class="spinner" aria-hidden="true"></span>'
                "回答作成中 "
                f'<span class="elapsed-clock"'
                f' data-elapsed-start="{server_start_ms}">'
                "経過 0:00</span></span></td>"
                '<td class="nowrap"><button type="button"'
                ' class="cancelbtn"'
                f' data-cancel-consultation="{CONSULT_ID}">'
                "停止する</button></td></tr>"
                "</tbody></table></div>"))

    page.route("**/ai-consultations/rows", rows_handler)
    held["route"].fulfill(
        status=201, content_type="application/json",
        body=json.dumps({"id": CONSULT_ID, "status": "running"}))

    row = _provisional_row(page)
    expect(row).to_contain_text("回答作成中")
    expect(page.locator("#ai-consult-history-wrap")).not_to_contain_text(
        "データ準備中")
    assert _elapsed_start(row) == start_ms, (
        "差し替え後の経過起点が押した時点から戻っています")


def test_failed_start_removes_provisional_row(page, app_server, db_url):
    _open_detail(page, app_server, db_url)
    held = _hold_start_request(page)

    page.locator("#ai-consult-form button[type=submit]").click()
    expect(dialog_message(page)).to_contain_text("開始しました")
    expect(_provisional_row(page)).to_contain_text("データ準備中")
    dialog_ok(page).click()

    held["route"].fulfill(
        status=500, content_type="application/json",
        body=json.dumps({"detail": "開始できませんでした（テスト）"},
                        ensure_ascii=False))

    # 仮の行は消え、空の表示へ戻り、既存のエラー表示で知らせる
    expect(page.locator("#ai-consult-history-wrap")).to_contain_text(
        "相談履歴はまだありません。")
    expect(page.locator("#ai-consult-history")).to_have_count(0)
    error = page.locator("#ai-consult-error")
    expect(error).to_be_visible()
    expect(error).to_contain_text("開始できませんでした（テスト）")


def test_provisional_row_survives_history_polling(page, app_server, db_url):
    """既存の実行中行の2秒ポーリングで仮の行が消えないこと。"""
    _seed_ai(db_url)
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO ai_consultations(code, skill_name, skill_markdown,"
            " connection_name, model, context, request, status)"
            " VALUES (%s, 'テストスキル', '本文', 'テスト接続', 'm1',"
            " '文脈', '要望', 'running')", (CODE,))
        conn.commit()
    page.goto(f"{app_server}/stocks/{CODE}")
    expect(page.locator("#ai-consult-history tbody tr")).to_have_count(1)
    held = _hold_start_request(page)

    page.locator("#ai-consult-form button[type=submit]").click()
    expect(dialog_message(page)).to_contain_text("開始しました")
    dialog_ok(page).click()
    expect(page.locator("#ai-consult-history tbody tr")).to_have_count(2)
    expect(_provisional_row(page)).to_contain_text("データ準備中")

    # ポーリング（2秒間隔）を跨いでも仮の行が先頭に残る
    page.wait_for_timeout(2600)
    expect(page.locator("#ai-consult-history tbody tr")).to_have_count(2)
    expect(_provisional_row(page)).to_contain_text("データ準備中")
    expect(page.locator("#ai-consult-history tbody tr").nth(1)).to_contain_text(
        "回答作成中")

    held["route"].abort()
    expect(page.locator("#ai-consult-history tbody tr")).to_have_count(1)
    expect(page.locator("#ai-consult-error")).to_be_visible()
