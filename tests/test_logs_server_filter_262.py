"""Issue #262 単位H＋Issue #287 PR-2: ログ画面のフィルタ。

仕様（合意済み）:
1. フィルタはサーバ側（DB）で絞り込み、GET /logs/rows が条件に
   合う直近200件の行フラグメント（<tr> 群）だけを返す。条件の
   意味と検索範囲は現行のまま:
   - severity: DEBUG/INFO/WARNING はその重大度以上、ERROR は
     ERROR のみ（現行 _SEVERITY_NUMBERS の閾値）。不正値は絞らない。
   - q: イベント名（body）と属性（attributes）の部分一致。
   - 並びは発生順（id 降順＝新しい順）で、ソートは付けない。
2. ページ本体: 「絞り込む」ボタンは無く（Issue #287 PR-2 で
   DESIGN.md のフィルタの型に統一）、レベル選択（#logs-severity）
   の change と検索入力（#logs-q）の変更（change、またはキー入力
   ごとの過剰なリクエストにならないデバウンス付き input）で
   /logs/rows を取得して表部分だけをその場で差し替え、ページ
   全体の再読み込みをしない（現行の GET フォーム送信は残さない）。
   Enter キー等でページ全体が再読み込みされる形も残さない。
   非同期競合は連番トークン＋AbortController で先行事例と揃える。
3. ページ本体の初期表示は現行どおりサーバ側で描画し、
   severity/q のクエリでも初期表示が絞り込まれる（互換）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LOGS = REPO_ROOT / "web" / "app" / "templates" / "logs.html"


def _seed_log(db, body, severity, number, attrs="{}"):
    db.execute(
        "INSERT INTO app_logs(ts, severity, severity_number, body, attributes)"
        " VALUES (now(), %s, %s, %s, %s::jsonb)",
        (severity, number, body, attrs),
    )
    db.commit()


def _seed(db):
    _seed_log(db, "app.started", "INFO", 9)
    _seed_log(db, "fetch.debug_detail", "DEBUG", 5)
    _seed_log(db, "fetch.code_failed", "ERROR", 17, '{"code": "9999"}')
    _seed_log(db, "fetch.warned", "WARN", 13)


def _rows(client, **params):
    r = client.get("/logs/rows", params=params)
    assert r.status_code == 200, r.text
    return r.text


def test_rows_no_params_returns_all_in_id_desc_order(client, db):
    _seed(db)
    text = _rows(client)
    # 新しい順（挿入順の逆）: WARN, ERROR, DEBUG, INFO の投入順の逆
    assert text.index("fetch.warned") < text.index("fetch.code_failed")
    assert text.index("fetch.code_failed") < text.index("fetch.debug_detail")
    assert text.index("fetch.debug_detail") < text.index("app.started")


def test_rows_severity_thresholds_match_current(client, db):
    _seed(db)
    text = _rows(client, severity="ERROR")
    assert "fetch.code_failed" in text and "app.started" not in text
    text = _rows(client, severity="WARNING")
    assert "fetch.code_failed" in text and "fetch.warned" in text
    assert "app.started" not in text and "fetch.debug_detail" not in text
    text = _rows(client, severity="INFO")
    assert "app.started" in text and "fetch.debug_detail" not in text
    text = _rows(client, severity="DEBUG")
    assert "fetch.debug_detail" in text and "app.started" in text
    text = _rows(client, severity="BOGUS")
    assert "app.started" in text and "fetch.code_failed" in text


def test_rows_q_matches_body_and_attributes(client, db):
    _seed(db)
    text = _rows(client, q="9999")
    assert "fetch.code_failed" in text and "app.started" not in text
    text = _rows(client, q="code_failed")
    assert "fetch.code_failed" in text and "app.started" not in text
    text = _rows(client, q="no-such-thing")
    assert "fetch.code_failed" not in text
    assert "ログがありません。" in text


def test_rows_limit_is_200_most_recent(client, db):
    for i in range(205):
        _seed_log(db, f"bulk.event.{i:03d}", "INFO", 9)
    db.commit()
    text = _rows(client)
    assert text.count("bulk.event.") == 200
    assert "bulk.event.204" in text
    assert "bulk.event.004" not in text


def test_rows_fragment_is_clean_markup(client, db):
    _seed(db)
    body = _rows(client).strip()
    assert body.startswith("<tr>"), body[:120]
    assert "<html" not in body and "動作ログ" not in body


def test_page_initial_render_still_filters_by_query(client, db):
    _seed(db)
    r = client.get("/logs", params={"severity": "ERROR"})
    assert r.status_code == 200
    assert "fetch.code_failed" in r.text and "app.started" not in r.text


def test_page_uses_partial_update_not_get_form():
    src = LOGS.read_text(encoding="utf-8")
    assert "/logs/rows" in src
    assert "AbortController" in src
    # GET フォーム送信（ページ全体の再読み込み）は残さない
    assert 'method="get"' not in src
    assert 'action="/logs"' not in src
    # ソートは付けない（発生順が意味を持つため）
    assert "sortable" not in src


# ------------------------------------------------- #287 PR-2: フィルタの型

def _logs_filter_form(src):
    m = re.search(
        r'<form[^>]*id="logs-filter-form"[^>]*>(.*?)</form>',
        src, re.S,
    )
    assert m, "#logs-filter-form がありません"
    return m.group(0), m.group(1)


def _resolve_handler(page, window):
    """addEventListener 登録箇所の周辺を返し、直接 applyLogsFilter に
    繋がらない場合は参照先の関数定義までたどった本文を返す。"""
    if "applyLogsFilter" in window:
        return window
    ident = re.search(r",\s*([A-Za-z_$][\w$]*)\s*\)", window)
    if ident:
        name = re.escape(ident.group(1))
        definition = re.search(
            rf"(?:function\s+{name}\s*\([^)]*\)|{name}\s*=\s*"
            rf"(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>)\s*\{{(.+?)\n\s*\}}",
            page, re.S,
        )
        if definition:
            return definition.group(1)
    return window


def test_logs_filter_has_no_filter_button():
    src = LOGS.read_text(encoding="utf-8")
    form, body = _logs_filter_form(src)
    assert "絞り込む" not in body, (
        "フィルタの型では「絞り込む」ボタンは無く、条件変更で"
        f"その場で差し替えるはずですが、ボタンが残っています: {form}"
    )
    # ボタンは「フィルタをクリア」（#910）だけを置く。
    assert body.count("<button") == 1, (
        f"#logs-filter-form 内のボタンはクリアだけのはずです: {form}"
    )
    assert 'id="logs-filter-clear"' in body, body
    assert "フィルタをクリア" in body, body
    assert 'type="submit"' not in form, (
        f"#logs-filter-form に submit が残っています: {form}"
    )
    # 絞り込みのコントロールそのものはフィルタ内に残る。
    assert 'id="logs-severity"' in body, body
    assert 'id="logs-q"' in body, body


def test_logs_severity_change_wires_partial_update():
    src = LOGS.read_text(encoding="utf-8")
    m = re.search(
        r"(?:logsSeverity|document\.getElementById\('logs-severity'\))"
        r"\.addEventListener\(\s*'change'",
        src,
    )
    assert m, (
        "#logs-severity に change イベントで部分更新する配線が"
        "ありません（現行は「絞り込む」ボタンの submit 経由だけです）"
    )
    window = src[m.start():m.start() + 1000]
    resolved = _resolve_handler(src, window)
    assert "applyLogsFilter" in resolved, (
        "#logs-severity の change ハンドラが行の差し替え"
        f"（applyLogsFilter）に繋がっていません: {window[:200]}"
    )
    # 差し替え先は従来どおりサーバ側の /logs/rows（連番＋Abort）。
    assert "/logs/rows" in src and "AbortController" in src


def test_logs_q_change_wires_partial_update():
    src = LOGS.read_text(encoding="utf-8")
    # #logs-q への change、またはデバウンス付き input の配線を探す。
    # 配線先は既存の行差し替え関数 applyLogsFilter であること。
    m = re.search(
        r"(?:logsQ|document\.getElementById\('logs-q'\))"
        r"\.addEventListener\(\s*'(change|input)'",
        src,
    )
    assert m, (
        "#logs-q に change／input イベントで部分更新する配線が"
        "ありません（現行は「絞り込む」ボタンの submit 経由だけです）"
    )
    event = m.group(1)
    window = src[m.start():m.start() + 1000]
    resolved = _resolve_handler(src, window)
    if event == "input":
        # input の場合はキー入力ごとの過剰なリクエストにならない
        # 形（デバウンス）であること: タイマの解除と張り直しがあり、
        # 遅延実行の中（またはその先）で applyLogsFilter を呼ぶ。
        assert "clearTimeout" in src and "setTimeout" in src, (
            "input イベントで発火する場合はデバウンス"
            "（clearTimeout＋setTimeout）が必要です"
        )
        assert "setTimeout" in resolved, (
            "#logs-q の input ハンドラにデバウンスの "
            f"setTimeout がありません: {window[:200]}"
        )
    assert "applyLogsFilter" in resolved or "setTimeout" in resolved, (
        f"#logs-q の {event} ハンドラが行の差し替え"
        f"（applyLogsFilter）に繋がっていません: {window[:200]}"
    )
    assert "/logs/rows" in src


def test_logs_filter_enter_does_not_reload_page():
    # 回帰ガード（現行でも submit の preventDefault で満たす）:
    # フォーム自体を無くす形でも、submit を preventDefault で
    # 止める形でもよいが、Enter でページ全体が再読み込みされる
    # 素の submit 経路を残さないこと。ブラウザでの実挙動は
    # tests_e2e/test_logs_filter_262.py が担う。
    src = LOGS.read_text(encoding="utf-8")
    if 'id="logs-filter-form"' not in src:
        return
    m = re.search(
        r"addEventListener\(\s*'submit'\s*,\s*([A-Za-z_$][\w$]*)",
        src,
    )
    assert m, (
        "#logs-filter-form が残る場合は、submit を止める配線が"
        "必要です（Enter キーで再読み込みされます）"
    )
    handler = m.group(1)
    # ハンドラ本人（applyLogsFilter 等）の定義に preventDefault が
    # あること。インラインの場合は登録箇所の周辺で確認する。
    definition = re.search(
        rf"(?:function\s+{re.escape(handler)}\s*\([^)]*\)|"
        rf"{re.escape(handler)}\s*=\s*(?:\([^)]*\)|[A-Za-z_$][\w$]*)"
        rf"\s*=>)\s*\{{(.+?)\n\s*\}}",
        src, re.S,
    )
    body = definition.group(1) if definition else src[m.start():m.start() + 500]
    assert "preventDefault" in body, (
        "#logs-filter-form の submit ハンドラが preventDefault を"
        "していません（Enter キーで再読み込みされます）"
    )
