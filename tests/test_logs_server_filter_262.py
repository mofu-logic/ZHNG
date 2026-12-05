"""Issue #262 単位H: ログ画面のフィルタの部分更新方式への移行。

仕様（合意済み）:
1. フィルタはサーバ側（DB）で絞り込み、GET /logs/rows が条件に
   合う直近200件の行フラグメント（<tr> 群）だけを返す。条件の
   意味と検索範囲は現行のまま:
   - severity: DEBUG/INFO/WARNING はその重大度以上、ERROR は
     ERROR のみ（現行 _SEVERITY_NUMBERS の閾値）。不正値は絞らない。
   - q: イベント名（body）と属性（attributes）の部分一致。
   - 並びは発生順（id 降順＝新しい順）で、ソートは付けない。
2. ページ本体: 「絞り込む」ボタン押下で /logs/rows を取得して
   表部分だけを差し替え、ページ全体の再読み込みをしない
   （現行の GET フォーム送信は残さない）。非同期競合は連番
   トークン＋AbortController で先行事例と揃える。
3. ページ本体の初期表示は現行どおりサーバ側で描画し、
   severity/q のクエリでも初期表示が絞り込まれる（互換）。
"""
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
