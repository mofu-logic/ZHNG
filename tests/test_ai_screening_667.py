"""Issue #667: AIスクリーニング画面（メニュー名は Issue #677 で
「AI相談」から「AIスクリーニング」に改名）。

仕様の正典は Issue #667。固定する振る舞い:

- サイドメニューは購入候補の次に「AIスクリーニング」
  （/ai-screening、Issue #677 で改名）。ページ見出し（h1）も
  「AIスクリーニング」で、個別銘柄のAI相談と混同しない。
  画面は AIスクリーニング節 → 銘柄の表の順。
- 母集団は保有銘柄と購入候補の和集合（銘柄ごとに1行）。
  区分は保有銘柄／購入候補／両方（Issue #767 で「保有のみ／
  候補のみ」から改名。メニューと単語を合わせる）。
- 表の列順・フィルタ（表の外、ツールバー行の上のチップ形）・
  ツールバー行・列の表示は
  Issue の仕様どおり。絞り込み・並べ替えはサーバ側
  （/ai-screening/rows の行フラグメント）。
- 要望テンプレートはスクリーニング専用テーブルに保存し、
  個別銘柄の要望テンプレートと共有しない。
- 実行は表示中の銘柄を上から順に評価し、点数と理由を返す。
  結果は相談履歴（ai_consultations）には残らない。直近の1回
  だけの保存は Issue #769（test_ai_screening_latest_769.py）。
  停止したら現在の銘柄を中断し、残りは開始せず、
  完了済みは残る。
"""
import re

import pytest

PAGE = "/ai-screening"
ROWS = "/ai-screening/rows"
RUNS = "/api/v1/ai-screening-runs"
TEMPLATES = "/api/v1/ai-screening-request-templates"

HEADERS = [
    "区分", "銘柄コード", "銘柄名", "方針", "業種", "現在値",
    "配当利回り", "優待込み利回り", "PER", "PBR", "自己資本比率",
    "時価総額（百万円）", "優待", "権利確定月", "点数", "理由",
]


@pytest.fixture(autouse=True)
def _clear_runs():
    from app.core import ai_screening

    ai_screening._RUNS.clear()
    yield
    ai_screening._RUNS.clear()


def _seed(db):
    # code, name, industry, held, candidate, policy, price, div,
    # benefit_status, benefit_value, per, pbr, equity, cap_m, months
    rows = [
        ("1111", "アルファ食品", "食料品", True, False, "配当・優待",
         1000, 40, "あり", 5000, 10, 1.0, 50, 100000, [3, 9]),
        ("2222", "ベータ銀行", "銀行業", False, True, "値上がり",
         2000, 20, "なし", None, 20, 2.0, 30, 500000, []),
        ("3333", "ガンマ食品", "食料品", True, True, "配当",
         500, 25, "未設定", None, 5, 0.5, 70, 10000, [12]),
        ("4444", "デルタ商事", None, False, True, None,
         None, None, "廃止", None, None, None, None, None, [3]),
        ("5555", "対象外工業", "機械", False, False, "配当",
         800, 16, "あり", 1000, 8, 0.8, 40, 20000, [6]),
    ]
    for (code, name, industry, held, candidate, policy, price, div,
         benefit, benefit_value, per, pbr, equity, cap, months) in rows:
        db.execute(
            "INSERT INTO stocks(code, name, market, industry)"
            " VALUES (%s, %s, '東証', %s)", (code, name, industry))
        if held:
            db.execute(
                "INSERT INTO holdings(code, account_type, broker,"
                " avg_price, shares) VALUES (%s, '特定', 'A証券',"
                " 900, 100)", (code,))
        if candidate:
            db.execute(
                "INSERT INTO candidates(code) VALUES (%s)", (code,))
        if policy:
            db.execute(
                "INSERT INTO stock_judgments(code, policy)"
                " VALUES (%s, %s)", (code, policy))
        db.execute(
            "INSERT INTO benefits(code, benefit_status,"
            " benefit_value, benefit_record_months)"
            " VALUES (%s, %s, %s, %s)",
            (code, benefit, benefit_value, months))
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " dividend_forecast, per, pbr, equity_ratio, market_cap_m)"
            " VALUES (%s, '2026-12-01', %s, %s, %s, %s, %s, %s)",
            (code, price, div, per, pbr, equity, cap))
    db.commit()


def _seed_connection(db, tools_enabled=False):
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES ('テスト接続',"
        " 'https://ai.example.test/v1', 'test-only-key',"
        " 'fake-model', %s) RETURNING id", (tools_enabled,),
    ).fetchone()
    db.commit()
    return row["id"]


def _codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


def _rows(client, **params):
    r = client.get(ROWS, params=params)
    assert r.status_code == 200, r.text
    return _codes(r.text)


# --------------------------------------------------------------- 画面

def test_page_menu_section_and_table(client, db):
    _seed(db)
    _seed_connection(db)
    html = client.get(PAGE).text
    # メニューは購入候補の次、区切り線の前
    assert (html.index('href="/candidates"')
            < html.index('href="/ai-screening"')
            < html.index("side-divider")
            < html.index('href="/assets"'))
    assert 'title="AIスクリーニング"' in html
    assert '<span class="side-label">AIスクリーニング</span>' in html
    assert "<h1>AIスクリーニング</h1>" in html
    assert ">AI相談<" not in html
    # AIスクリーニング節が表より前
    assert html.index("AIスクリーニング") < html.index(
        'id="ai-screening-table"')
    # 節の入力とボタン
    assert "テンプレート" in html
    assert "使用するAI" in html
    assert 'rows="5"' in html
    assert "テンプレートを保存する" in html
    assert "表示中の銘柄で実行する" in html
    assert "停止する" in html
    # 実行前の件数表示
    assert "対象銘柄：4件" in html
    assert "データ数：4件" in html
    # 列順
    table = re.search(
        r'<table[^>]*id="ai-screening-table".*?</table>',
        html, re.DOTALL).group(0)
    headers = [
        re.sub(r"<[^>]+>", "", inner).strip()
        for _attrs, inner in re.findall(
            r"<th\b([^>]*)>(.*?)</th>", table, re.DOTALL)
    ]
    assert headers == HEADERS
    # 列の表示（識別列は固定）とサーバ側ソート
    assert "data-column-toggle" in table
    assert table.count("data-column-fixed") == 2
    assert 'data-sort-mode="server"' in table
    # フィルタは表の外（ツールバー行の上のチップ形。Issue #669）
    assert "table-filter-row" not in html
    assert "フィルタをクリア" not in table
    filters = html[html.index('class="filters"'):
                   html.index('class="tbltoolbar"')]
    assert "フィルタをクリア" in filters
    for label in ("区分", "方針", "業種", "優待", "権利確定月"):
        assert label in filters
    # 区分フィルタの選択肢はメニューと単語を合わせる（Issue #767）
    assert ">保有銘柄</option>" in filters
    assert ">購入候補</option>" in filters
    assert ">両方</option>" in filters
    assert "保有のみ" not in html
    assert "候補のみ" not in html
    # 銘柄コード・銘柄名のフィルタは付けない
    assert 'id="sf-code"' not in html
    assert 'id="sf-name"' not in html


def test_page_without_connection_disables_run(client, db):
    _seed(db)
    html = client.get(PAGE).text
    assert "モデル接続が未登録です" in html
    run_btn = re.search(
        r'<button[^>]*id="screening-run"[^>]*>', html).group(0)
    assert "disabled" in run_btn


def test_rows_population_category_and_values(client, db):
    _seed(db)
    r = client.get(ROWS)
    assert _codes(r.text) == ["1111", "2222", "3333", "4444"]
    assert '<td class="nowrap">保有銘柄</td>' in r.text
    assert '<td class="nowrap">購入候補</td>' in r.text
    assert '<td class="nowrap">両方</td>' in r.text
    assert "保有のみ" not in r.text
    assert "候補のみ" not in r.text
    # 銘柄コードは外部リンク、銘柄名は銘柄詳細
    assert 'href="https://finance.yahoo.co.jp/quote/1111"' in r.text
    assert 'href="/stocks/1111"' in r.text
    # 方針・業種・利回り・時価総額・権利確定月
    assert "配当・優待" in r.text
    assert "食料品" in r.text
    assert "4.00%" in r.text          # 1111 配当利回り
    assert "9.00%" in r.text          # 1111 優待込み利回り
    assert "100,000" in r.text        # 時価総額（百万円）
    assert "3月・9月" in r.text
    assert "廃止" in r.text


# ----------------------------------------------------------- フィルタ

def test_filter_category_policy_industry_benefit_month(client, db):
    _seed(db)
    assert _rows(client, category="held") == ["1111"]
    assert _rows(client, category="candidate") == ["2222", "4444"]
    assert _rows(client, category="both") == ["3333"]
    assert _rows(client, industry="食料品") == ["1111", "3333"]
    assert _rows(client, benefit_status="あり") == ["1111"]
    assert _rows(client, benefit_status="廃止") == ["4444"]
    assert _rows(client, record_month=3) == ["1111", "4444"]
    assert _rows(client, record_month=12) == ["3333"]


def test_filter_policy_any_and_all(client, db):
    _seed(db)
    r = client.get(ROWS, params=[
        ("policy", "配当"), ("policy", "優待"),
        ("policy_match", "any")])
    assert _codes(r.text) == ["1111", "3333"]
    r = client.get(ROWS, params=[
        ("policy", "配当"), ("policy", "優待"),
        ("policy_match", "all")])
    assert _codes(r.text) == ["1111"]


def test_filter_numeric_ranges(client, db):
    _seed(db)
    assert _rows(client, yield_min=4) == ["1111", "3333"]
    assert _rows(client, yield_max=1) == ["2222"]
    assert _rows(client, benefit_yield_min=9) == ["1111"]
    assert _rows(client, per_min=10, per_max=20) == ["1111", "2222"]
    assert _rows(client, pbr_max=1) == ["1111", "3333"]
    assert _rows(client, equity_min=50) == ["1111", "3333"]
    assert _rows(client, price_min=1000) == ["1111", "2222"]
    assert _rows(client, price_max=500) == ["3333"]
    assert _rows(client, market_cap_min=100000) == ["1111", "2222"]
    assert _rows(client, market_cap_max=10000) == ["3333"]


def test_sort_server_side(client, db):
    _seed(db)
    assert _rows(client, sort="price", dir="desc") == [
        "2222", "1111", "3333", "4444"]
    assert _rows(client, sort="dividend_yield", dir="asc") == [
        "4444", "2222", "1111", "3333"]
    assert _rows(client, sort="code", dir="desc") == [
        "4444", "3333", "2222", "1111"]


# ------------------------------------------------- 要望テンプレート

def test_screening_templates_crud_and_not_shared(client, db):
    r = client.post(TEMPLATES, json={
        "name": "配当の持続性", "body": "配当の持続性を評価してください"})
    assert r.status_code == 201, r.text
    tpl = r.json()
    assert tpl["name"] == "配当の持続性"
    # 個別銘柄の要望テンプレートとは共有しない
    assert client.get("/api/v1/ai-request-templates").json() == []
    listed = client.get(TEMPLATES).json()
    assert [t["id"] for t in listed] == [tpl["id"]]
    r = client.put(f"{TEMPLATES}/{tpl['id']}", json={
        "name": "配当の持続性2", "body": "差し替えた本文"})
    assert r.status_code == 200, r.text
    assert r.json()["body"] == "差し替えた本文"
    assert client.delete(
        f"{TEMPLATES}/{tpl['id']}").status_code == 204
    assert client.get(TEMPLATES).json() == []
    assert client.get(f"{TEMPLATES}/99999").status_code == 404


def test_screening_template_validation(client, db):
    for payload in ({"name": "", "body": "本文"},
                    {"name": "名前", "body": "  "},
                    {}):
        r = client.post(TEMPLATES, json=payload)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]


def test_page_shows_screening_templates_only(client, db):
    _seed(db)
    _seed_connection(db)
    client.post(TEMPLATES, json={
        "name": "スクリーニング専用", "body": "専用の本文"})
    client.post("/api/v1/ai-request-templates", json={
        "name": "個別銘柄用", "body": "個別の本文"})
    html = client.get(PAGE).text
    assert "スクリーニング専用" in html
    assert "個別銘柄用" not in html


# --------------------------------------------------------------- 実行

def _answer_payload(text):
    return {"choices": [{"message": {"content": text}}]}


def test_run_scores_in_order_and_not_in_consultations(
        client, db, monkeypatch):
    from app.core import ai_screening

    _seed(db)
    connection_id = _seed_connection(db)
    seen = []

    def fake_post_chat(connection, messages, tools=None,
                       timeout=None, is_cancelled=None,
                       trace_label=None):
        user = messages[-1]["content"]
        code = re.search(r"銘柄コード: (\d{4})", user).group(1)
        seen.append(code)
        score = {"1111": 80, "3333": 65}[code]
        return _answer_payload(
            f"点数：{score}\n理由：{code} の評価理由です。"
            "尺度は100点満点です。")

    monkeypatch.setattr(ai_screening, "_post_chat", fake_post_chat)
    r = client.post(RUNS, json={
        "codes": ["1111", "3333"],
        "connection_id": connection_id,
        "request": "配当の持続性を評価してください",
    })
    assert r.status_code == 201, r.text
    run_id = r.json()["id"]
    # 表示中の並びの上から順に実行する
    assert seen == ["1111", "3333"]
    run = client.get(f"{RUNS}/{run_id}").json()
    assert run["status"] == "succeeded"
    assert run["total_count"] == 2
    assert run["done_count"] == 2
    items = {item["code"]: item for item in run["items"]}
    assert items["1111"]["score"] == 80
    assert "評価理由" in items["1111"]["reason"]
    assert items["3333"]["score"] == 65
    # 結果は相談履歴に残らない（直近1回の保存は #769）
    count = db.execute(
        "SELECT COUNT(*) AS n FROM ai_consultations").fetchone()["n"]
    assert count == 0
    # 行フラグメントに点数と理由（省略＋ホバー全文）が入る
    fragment = client.get(
        ROWS, params={"run_id": run_id}).text
    assert ">80<" in fragment
    assert "memo-tip" in fragment
    # 点数ソートはサーバ側（結果の無い行は末尾）
    assert _rows(client, run_id=run_id, sort="score",
                 dir="desc") == ["1111", "3333", "2222", "4444"]


def test_run_validation(client, db):
    _seed(db)
    connection_id = _seed_connection(db)
    r = client.post(RUNS, json={
        "codes": [], "connection_id": connection_id,
        "request": "評価してください"})
    assert r.status_code == 422 and r.json()["detail"]
    r = client.post(RUNS, json={
        "codes": ["1111"], "connection_id": connection_id,
        "request": "  "})
    assert r.status_code == 422 and r.json()["detail"]
    r = client.post(RUNS, json={
        "codes": ["1111"], "connection_id": 99999,
        "request": "評価してください"})
    assert r.status_code == 404 and r.json()["detail"]
    r = client.post(RUNS, json={
        "codes": ["5555"], "connection_id": connection_id,
        "request": "評価してください"})
    assert r.status_code == 422 and r.json()["detail"]


def test_run_one_failure_does_not_stop_rest(client, db, monkeypatch):
    from app.core import ai_screening

    _seed(db)
    connection_id = _seed_connection(db)

    def fake_post_chat(connection, messages, **kwargs):
        if "銘柄コード: 1111" in messages[-1]["content"]:
            raise RuntimeError("接続できませんでした")
        return _answer_payload("点数：50\n理由：普通です。")

    monkeypatch.setattr(ai_screening, "_post_chat", fake_post_chat)
    r = client.post(RUNS, json={
        "codes": ["1111", "2222"],
        "connection_id": connection_id,
        "request": "評価してください",
    })
    run = client.get(f"{RUNS}/{r.json()['id']}").json()
    assert run["status"] == "succeeded"
    items = {item["code"]: item for item in run["items"]}
    assert items["1111"]["score"] is None
    assert "接続できませんでした" in items["1111"]["reason"]
    assert items["2222"]["score"] == 50


def test_cancel_stops_current_and_rest_not_started(db):
    from app.core import ai_screening
    from app.core.ai_chat_client import ConsultationCancelled

    _seed(db)
    connection_id = _seed_connection(db)
    run = ai_screening.start_run(
        ["1111", "2222", "3333"], connection_id, "評価してください")
    evaluated = []

    def evaluate(code, is_cancelled):
        evaluated.append(code)
        if code == "2222":
            ai_screening.cancel_run(run["id"])
            raise ConsultationCancelled("取り消されました")
        return 70.0, "理由です"

    ai_screening.execute_run(run["id"], evaluate=evaluate)
    finished = ai_screening.get_run(run["id"])
    assert finished["status"] == "cancelled"
    # 残り（3333）は開始しない
    assert evaluated == ["1111", "2222"]
    items = {item["code"]: item for item in finished["items"]}
    # 完了済みの点数・理由は残る
    assert items["1111"]["score"] == 70
    assert items["2222"]["score"] is None
    assert items["3333"]["score"] is None


def test_second_run_rejected_while_running(client, db):
    _seed(db)
    connection_id = _seed_connection(db)
    from app.core import ai_screening

    run = ai_screening.start_run(
        ["1111"], connection_id, "評価してください")
    r = client.post(RUNS, json={
        "codes": ["2222"], "connection_id": connection_id,
        "request": "評価してください",
    })
    assert r.status_code == 409 and r.json()["detail"]
    ai_screening.cancel_run(run["id"])
    ai_screening.execute_run(
        run["id"], evaluate=lambda code, is_cancelled: (1.0, "理由"))


def test_parse_screening_answer():
    from app.core.ai_screening import parse_screening_answer

    assert parse_screening_answer(
        "点数：82.5\n理由：配当が安定しています。") == (
            82.5, "配当が安定しています。")
    assert parse_screening_answer(
        "**点数**: 7\n**理由**: 優待が魅力的です。") == (
            7.0, "優待が魅力的です。")
    score, reason = parse_screening_answer("評価できませんでした。")
    assert score is None
    assert "点数を読み取れませんでした" in reason
    assert "評価できませんでした" in reason


def test_run_with_tools_enabled_connection(client, db, monkeypatch):
    """Web参照が有効な接続ではツール往復の仕組みを使う。"""
    from app.core import ai_screening

    _seed(db)
    connection_id = _seed_connection(db, tools_enabled=True)
    captured = {}

    def fake_run_with_tools(connection, messages, consultation_id,
                            started, **kwargs):
        captured["consultation_id"] = consultation_id
        captured["tools"] = kwargs["tool_definitions"]
        captured["system"] = messages[0]["content"]
        return "点数：42\n理由：ツールで確認しました。", 1

    monkeypatch.setattr(
        ai_screening, "run_with_tools", fake_run_with_tools)
    r = client.post(RUNS, json={
        "codes": ["1111"], "connection_id": connection_id,
        "request": "評価してください",
    })
    assert r.status_code == 201, r.text
    run = client.get(f"{RUNS}/{r.json()['id']}").json()
    assert run["items"][0]["score"] == 42
    # 相談レコードは作らないため consultation_id は渡さない
    assert captured["consultation_id"] is None
    assert captured["tools"]
    assert "web_fetch" in captured["system"]


def test_run_get_and_cancel_unknown_or_finished(client, db, monkeypatch):
    from app.core import ai_screening

    _seed(db)
    connection_id = _seed_connection(db)
    assert client.get(f"{RUNS}/no-such-run").status_code == 404
    assert client.post(f"{RUNS}/no-such-run/cancel").status_code == 404
    monkeypatch.setattr(
        ai_screening, "_post_chat",
        lambda *a, **k: _answer_payload("点数：1\n理由：理由です。"))
    r = client.post(RUNS, json={
        "codes": ["1111"], "connection_id": connection_id,
        "request": "評価してください",
    })
    run_id = r.json()["id"]
    # 完了後の停止は理由付きで拒否する
    cancel = client.post(f"{RUNS}/{run_id}/cancel")
    assert cancel.status_code == 409
    assert cancel.json()["detail"]


def test_filter_unclassified_industry_and_sort_reason(
        client, db, monkeypatch):
    from app.core import ai_screening

    _seed(db)
    assert _rows(client, industry="__unclassified__") == ["4444"]
    connection_id = _seed_connection(db)
    monkeypatch.setattr(
        ai_screening, "_post_chat",
        lambda connection, messages, **k: _answer_payload(
            "点数：10\n理由：あいうえおの理由です。"))
    r = client.post(RUNS, json={
        "codes": ["2222", "1111"], "connection_id": connection_id,
        "request": "評価してください",
    })
    run_id = r.json()["id"]
    # 理由ソートでも結果の無い行は末尾
    codes = _rows(client, run_id=run_id, sort="reason", dir="asc")
    assert codes[:2] == ["1111", "2222"]
    assert codes[2:] == ["3333", "4444"]


# ------------------------------------------- レビュー要対応（PR #668）

def test_readme_screen_list_has_ai_screening():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    # 画面一覧の正は docs/screens/README.md。README はそこへの
    # ポインタだけを持つ（#693）。
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "docs/screens/README.md" in readme
    screens = (root / "docs" / "screens" / "README.md").read_text(
        encoding="utf-8")
    row = "| AIスクリーニング | /ai-screening |" \
        " [ai-screening.md](ai-screening.md) |"
    assert row in screens
    # 購入候補と資産の間（メニューと同じ並び）
    assert (screens.index("| 購入候補 |") < screens.index(row)
            < screens.index("| 資産 |"))


def test_page_reconnects_to_running_run(client, db):
    """実行中の再読み込み・別タブでも進捗確認と停止ができる。

    完了後は再接続せず、保存済みの直近1回として点数・理由と
    進捗文言が画面に出る（Issue #769）。
    """
    from app.core import ai_screening

    _seed(db)
    connection_id = _seed_connection(db)
    run = ai_screening.start_run(
        ["1111", "2222"], connection_id, "評価してください")
    html = client.get(PAGE).text
    # 実行中の実行が画面に渡り、ポーリング再開と停止ができる
    assert run["id"] in html
    assert "pollRun" in html
    # 停止ボタンが見え、実行ボタンは無効（サーバ描画の初期状態）
    assert "id=\"screening-stop\" class=\"subbtn is-hidden\"" not in html
    run_btn = re.search(
        r"<button[^>]*id=\"screening-run\"[^>]*>", html).group(0)
    assert "disabled" in run_btn
    # 進捗が初期表示される
    assert "0／2銘柄 完了" in html
    # 完了後は再接続しないが、直近1回として結果が画面に出る
    ai_screening.execute_run(
        run["id"],
        evaluate=lambda code, is_cancelled: (70.0, "完了後の理由"))
    html = client.get(PAGE).text
    assert "完了後の理由" in html
    assert "2／2銘柄 完了（完了しました）" in html
    assert "id=\"screening-stop\" class=\"subbtn is-hidden\"" in html
    run_btn = re.search(
        r"<button[^>]*id=\"screening-run\"[^>]*>", html).group(0)
    assert "disabled" not in run_btn


def test_execute_run_start_failure_finishes_failed(db, monkeypatch):
    """実行開始時のDB取得で例外が出ても running のまま固着しない。"""
    from app.core import ai_screening

    _seed(db)
    connection_id = _seed_connection(db)
    run = ai_screening.start_run(
        ["1111"], connection_id, "評価してください")

    def broken_db():
        raise RuntimeError("DBに接続できませんでした")

    monkeypatch.setattr(ai_screening, "db", broken_db)
    ai_screening.execute_run(run["id"])
    finished = ai_screening.get_run(run["id"])
    assert finished["status"] == "failed"
    assert "DBに接続できませんでした" in (finished["error"] or "")
    # 固着していないので次の実行を開始できる
    monkeypatch.undo()
    next_run = ai_screening.start_run(
        ["1111"], connection_id, "評価してください")
    assert next_run["status"] == "running"


def test_run_and_stop_buttons_guard_double_press_and_failure(
        client, db):
    """実行・停止は押した直後に無効化し、通信失敗時は理由を
    表示してボタンが戻る（保有株のニュース・withBusy の型）。"""
    _seed(db)
    _seed_connection(db)
    html = client.get(PAGE).text
    # 実行・停止とも withBusy で包む（押した直後に無効化され、
    # 失敗時も finally で戻る）
    assert "withBusy(runBtn" in html
    assert "withBusy(stopBtn" in html
    # 通信失敗（fetch の例外）でも理由を表示する
    assert "接続を確認して、もう一度実行してください" in html
    assert "接続を確認して、もう一度停止してください" in html
