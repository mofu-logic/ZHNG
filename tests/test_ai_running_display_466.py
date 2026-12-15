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
5. 履歴一覧の部分更新では、行を差し替えた直後にブラウザ側で
   経過時間を再計算する（サーバ初期値のまま次のtickを待つと
   時計ずれの分だけ表示が戻って見える）。相談ページは
   読み込み直後に共通スクリプトが再計算する現行を保つ。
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
    (True, "collecting", "収集中"),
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


# --- 経過秒数が差し替えのたびに戻る不具合の回帰テスト ---
#
# 履歴一覧は2秒ごとにサーバ行を innerHTML で差し替える。差し替え
# 直後の行はサーバ計算の初期値で描かれ、次の1秒tickでブラウザ
# 計算の値に戻るため、時計ずれの分だけ表示が戻って見える。
# 契約: 部分更新で差し替えた直後に、次のtickを待たずブラウザ側で
# 経過時間を再計算して表示する（サーバ初期値は残してよい）。
# 相談ページは meta refresh の全画面更新で、共通スクリプトが
# 読み込み直後に再計算する現行を壊さない。
#
# 実装方式は固定しない。差し替え直後の再計算呼び出し、再計算を
# 含む共通ヘルパーの呼び出し、インライン再計算、再計算する
# MutationObserver、再計算を起こすイベント通知のいずれでもよい。


def _template_text(name):
    return (REPO_ROOT / "web/app/templates" / name).read_text(
        encoding="utf-8")


def _strip_js_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", src)


def _brace_body(src, open_brace):
    """src[open_brace] == '{' から対応する '}' までの本文を返す。"""
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_brace + 1:i]
    return src[open_brace + 1:]


def _function_bodies(src):
    """関数名 -> 本文。宣言・代入・アロー関数の素朴な収集。"""
    bodies = {}
    patterns = [
        r"function\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{",
        r"(?:window\.)?([A-Za-z_$][\w$]*)\s*=\s*"
        r"(?:async\s+)?function\s*\([^)]*\)\s*\{",
        r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
        r"(?:async\s*)?\([^)]*\)\s*=>\s*\{",
    ]
    for pattern in patterns:
        for m in re.finditer(pattern, src):
            bodies.setdefault(
                m.group(1), _brace_body(src, m.end() - 1))
    return bodies


def _recalculates_elapsed(body, bodies, depth=0):
    """本文がブラウザ時刻で経過時間を再計算するか（間接呼び出し含む）。"""
    if body is None or depth > 3:
        return False
    direct = (
        ("elapsedStart" in body or "data-elapsed-start" in body)
        and "Date.now" in body)
    if direct:
        return True
    for name in re.findall(r"([A-Za-z_$][\w$]*)\s*\(", body):
        if "elapsed" in name.lower() and name in bodies:
            return True
        if name in bodies and _recalculates_elapsed(
                bodies[name], bodies, depth + 1):
            return True
    return False


def test_history_partial_update_recalculates_elapsed_immediately():
    base = _strip_js_comments(_template_text("base.html"))
    stock = _strip_js_comments(_template_text("stock_detail.html"))
    bodies = _function_bodies(base + "\n" + stock)

    # MutationObserver で差し替えを検知して再計算する方式も可。
    for src in (base, stock):
        for m in re.finditer(r"MutationObserver", src):
            window = src[m.start():m.start() + 2000]
            if _recalculates_elapsed(window, bodies):
                return

    refresh = bodies.get("refreshHistory")
    assert refresh is not None, "履歴の部分更新（refreshHistory）がありません"

    swap = re.search(r"\.innerHTML\s*=", refresh)
    if swap is None:
        # 差し替え自体を共通ヘルパーへ移す方式: そのヘルパーの中で
        # innerHTML の直後に再計算していれば契約を満たす。
        for name in re.findall(r"([A-Za-z_$][\w$]*)\s*\(", refresh):
            body = bodies.get(name, "")
            inner = re.search(r"\.innerHTML\s*=", body)
            if inner and _recalculates_elapsed(
                    body[inner.end():], bodies):
                return
        raise AssertionError(
            "履歴の部分更新で innerHTML 差し替えが見つかりません")

    after_swap = refresh[swap.end():]
    # インラインで再計算する方式も可。
    if _recalculates_elapsed(after_swap, bodies):
        return
    # 再計算を起こすイベント通知も可（受け側が再計算すること）。
    event = re.search(
        r"dispatchEvent\(\s*new\s+\w+\(\s*['\"]([^'\"]+)['\"]",
        after_swap)
    if event:
        listener = re.search(
            r"addEventListener\(\s*['\"]" + re.escape(event.group(1))
            + r"['\"]", base + stock)
        if listener and _recalculates_elapsed(
                (base + stock)[listener.start():listener.start() + 2000],
                bodies):
            return
    raise AssertionError(
        "履歴の部分更新で innerHTML を差し替えた直後に、ブラウザ側で"
        "経過時間を再計算していません。差し替え直後はサーバ計算の"
        "初期値が表示され、次の1秒tickでブラウザ計算の値に戻るため、"
        "時計ずれの分だけ経過秒数が戻って見えます。差し替えの直後"
        "（次のtickを待たず）に再計算してください")


def test_common_script_recalculates_elapsed_on_load():
    # 相談ページ（meta refresh の全画面更新）の現行を壊さない:
    # 共通スクリプトは読み込み直後に再計算し、以後1秒ごとに更新する。
    base = _strip_js_comments(_template_text("base.html"))
    bodies = _function_bodies(base)
    recalc_names = [
        name for name, body in bodies.items()
        if _recalculates_elapsed(body, bodies)
        and "elapsedStart" in body and "Date.now" in body]
    assert recalc_names, (
        "共通スクリプトに、開始時刻（data-elapsed-start）から"
        "ブラウザ時刻で経過時間を再計算する処理がありません")
    for name in recalc_names:
        assert re.search(r"Date\.now\(\)\s*-", bodies[name]), (
            "経過時間は開始 epoch ms からブラウザ時刻で計算してください")
        # 定義と setInterval 登録以外の参照 = 読み込み直後の実行。
        uses = [
            line for line in base.splitlines()
            if re.search(r"\b" + re.escape(name) + r"\b", line)
            and "function " + name not in line
            and "setInterval" not in line]
        assert uses, (
            "共通スクリプトが読み込み直後に経過時間を再計算して"
            "いません（1秒tick待ちになっています）")
