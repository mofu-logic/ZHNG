"""Issue #466: AI相談の実行中表示（スピナー＋経過時間）と停止ボタン。

固定する契約:
1. 実行中表示はフェーズ分離トグルの状態にかかわらず、回転
   スピナー＋状態文言＋経過時間（カウントアップ）で統一する。
   スピナーは新規部品として DESIGN.md 部品目録と部品見本にあり、
   prefers-reduced-motion で止まる。
2. 履歴一覧の実行中の行では、押せない「回答を見る」の代わりに
   「停止する」ボタン（.cancelbtn）を置く。相談ページにも
   実行中は同じボタンを置く。
3. 「回答を見る」は行内ボタン（通常）.rowbtn の形に揃え、
   削除は .delbtn のまま。取消した行は「取消」と表示し削除できる。
4. 相談ページは実行中だけ自動更新する。
"""

import re
from pathlib import Path

import pytest

from conftest import seed_stock_holding

CODE = "9999"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _insert_consultation(db, status, skill_name, phase=None,
                         phased=False):
    row = db.execute(
        "INSERT INTO ai_consultations(code, skill_name, skill_markdown,"
        " connection_name, model, context, request, answer,"
        " elapsed_seconds, status, error, phase_separation_enabled,"
        " current_phase)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (CODE, skill_name, "スキル本文", "テスト接続", "fake-model-1",
         "文脈", "要望", "回答本文", 1.5, status, None, phased, phase),
    ).fetchone()
    db.commit()
    return row["id"]


def _row_for(html, skill_name):
    for match in re.finditer(r"<tr>.*?</tr>", html, re.DOTALL):
        if skill_name in match.group(0):
            return match.group(0)
    raise AssertionError(f"行がありません: {skill_name}")


def _history(client):
    r = client.get(f"/stocks/{CODE}/ai-consultations/rows")
    assert r.status_code == 200, r.text
    return r.text


@pytest.mark.parametrize("phased,phase,label", [
    (False, None, "回答作成中"),
    (True, "planning", "計画中"),
    (True, "writing", "執筆中"),
])
def test_history_running_row_shows_spinner_elapsed_and_stop(
        client, db, phased, phase, label):
    seed_stock_holding(db)
    cid = _insert_consultation(
        db, "running", "実行中スキル", phase=phase, phased=phased)
    row = _row_for(_history(client), "実行中スキル")
    assert 'class="spinner"' in row
    assert label in row
    assert "経過" in row
    assert "data-elapsed-start" in row
    assert re.search(
        r'<button[^>]*class="cancelbtn"[^>]*'
        r'data-cancel-consultation="%d"[^>]*>\s*停止する\s*</button>'
        % cid, row), row
    assert "回答を見る" not in row
    assert "削除" not in row


def test_history_succeeded_row_view_is_rowbtn(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "succeeded", "完了スキル")
    row = _row_for(_history(client), "完了スキル")
    assert re.search(
        r'<a[^>]*class="rowbtn"[^>]*href="/consultations/%d"'
        r'[^>]*>\s*回答を見る\s*</a>' % cid, row), row
    assert 'class="delbtn"' in row and "削除" in row
    assert 'class="spinner"' not in row


@pytest.mark.parametrize("status,label", [
    ("failed", "失敗"), ("cancelled", "取消")])
def test_history_finished_row_disabled_view_and_delete(
        client, db, status, label):
    seed_stock_holding(db)
    _insert_consultation(db, status, "終了スキル")
    row = _row_for(_history(client), "終了スキル")
    assert label in row
    assert re.search(
        r'<button[^>]*class="rowbtn"[^>]*disabled[^>]*>'
        r'\s*回答を見る\s*</button>', row), row
    assert 'class="delbtn"' in row and "削除" in row
    assert "停止する" not in row
    assert 'class="spinner"' not in row


def test_consultation_page_running_shows_spinner_stop_and_refresh(
        client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "running", "実行中スキル")
    r = client.get(f"/consultations/{cid}")
    assert r.status_code == 200, r.text
    assert 'class="spinner"' in r.text
    assert "回答作成中" in r.text
    assert "経過" in r.text and "data-elapsed-start" in r.text
    assert re.search(
        r'<button[^>]*class="cancelbtn"[^>]*id="consultation-stop"'
        r'[^>]*>\s*停止する\s*</button>', r.text), r.text
    assert '<meta http-equiv="refresh" content="2">' in r.text
    assert re.search(
        r'<button[^>]*id="consultation-delete"[^>]*disabled',
        r.text), r.text


def test_consultation_page_cancelled(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "cancelled", "取消スキル")
    r = client.get(f"/consultations/{cid}")
    assert r.status_code == 200, r.text
    assert "取消" in r.text
    assert "取り消されました" in r.text
    assert 'class="spinner"' not in r.text
    assert 'id="consultation-stop"' not in r.text
    assert 'http-equiv="refresh"' not in r.text


def test_consultation_page_succeeded_has_no_refresh(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "succeeded", "完了スキル")
    r = client.get(f"/consultations/{cid}")
    assert r.status_code == 200, r.text
    assert 'http-equiv="refresh"' not in r.text
    assert 'class="spinner"' not in r.text


def test_spinner_component_in_design_catalog_and_css(client, db):
    seed_stock_holding(db)
    design = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
    assert "実行中表示" in design
    assert "スピナー" in design
    assert "prefers-reduced-motion" in design
    css = (REPO_ROOT / "web/app/static/app.css").read_text(
        encoding="utf-8")
    assert ".spinner" in css
    assert "@keyframes" in css and "rotate(360deg)" in css
    reduced = css.split("prefers-reduced-motion: reduce", 1)[1]
    assert ".spinner" in reduced and "animation: none" in reduced
    r = client.get("/component-catalog")
    assert r.status_code == 200, r.text
    assert "<h2>実行中表示</h2>" in r.text
    assert 'class="spinner"' in r.text


def test_elapsed_clock_format():
    from app.core.ai_consultation_display import format_elapsed_clock

    assert format_elapsed_clock(0) == "0:00"
    assert format_elapsed_clock(7) == "0:07"
    assert format_elapsed_clock(65) == "1:05"
    assert format_elapsed_clock(754) == "12:34"
    assert format_elapsed_clock(3723) == "1:02:03"
    assert format_elapsed_clock(-5) == "0:00"
