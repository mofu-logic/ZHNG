"""Issue #995: AIでの優待情報取得（データ更新画面）のテスト。

仕様（モック合意済み）:
- 対象は優待内容・権利確定月・公式優待ページURLのいずれかが空欄で、
  優待種別が「なし」ではない銘柄（「廃止」は対象外）。
- 空欄だけを埋め、入力済みは上書きしない。優待体感額は埋めない。
- 公式ページの内容が入力済みと食い違う場合は上書きせず「要確認」。
- 確認できなかった場合は未設定のまま残し、次回も対象になる。
  公式ページで優待なしと確認できた場合だけ「なし」にする。
- 1銘柄ずつ順に処理し、1銘柄の失敗で全体を止めない。結果は保存し、
  再読み込みでも実行中表示と前回結果が見える。
- 要約と結果バッジは「更新成功」を使う。

実時刻・実ネットワークには依存しない（モデル呼び出しはフェイク）。
"""
import pytest

from app.core import ai_benefit_fetch as bf
from conftest import seed_settings

CONNECTION = {
    "id": 1, "name": "接続A", "endpoint": "http://model.invalid/v1",
    "api_key": None, "model": "model-a", "tools_enabled": True,
    "timeout_seconds": 600, "max_tool_rounds": None,
    "temperature": None, "top_p": None, "top_k": None,
    "repeat_penalty": None,
}


def _seed_connection(db, name="接続A", tools_enabled=True):
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES (%s, 'http://model.invalid/v1', NULL,"
        " 'model-a', %s) RETURNING id",
        (name, tools_enabled),
    ).fetchone()
    db.commit()
    return row["id"]


def _seed_stock(db, code, name="テスト銘柄", status=None, desc=None,
                months=None, url=None, value=None, holding=True):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING", (code, name))
    if holding:
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, '特定', 1000, 100)", (code,))
    if status is not None:
        db.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_desc,"
            " benefit_record_months, benefit_official_url, benefit_value)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (code, status, desc, months or [], url, value))
    db.commit()


def _benefit(db, code):
    return db.execute(
        "SELECT * FROM benefits WHERE code = %s", (code,)).fetchone()


def _answer(judgment="あり", desc="クオカード1,000円分（100株以上）",
            months="3月", url="https://example.co.jp/ir/benefit/",
            conflict="なし", reason=""):
    return (
        f"判定：{judgment}\n優待内容：{desc}\n権利確定月：{months}\n"
        f"公式優待ページURL：{url}\n食い違い：{conflict}\n理由：{reason}\n")


def _run_with_answers(db, answers):
    """answers: code -> 回答文字列 or 例外。実行して latest を返す。"""
    _seed_connection(db)
    with bf.db() as conn:
        run = bf.start_benefit_fetch(conn)

    def fetch_one(connection, stock, today):
        answer = answers[stock["code"]]
        if isinstance(answer, Exception):
            raise answer
        return bf.parse_answer(answer)

    bf.run_benefit_fetch(run["id"], fetch_one=fetch_one)
    with bf.db() as conn:
        return bf.latest_benefit_fetch(conn)


# ---------------------------------------------------------------- parse

def test_parse_answer_full():
    parsed = bf.parse_answer(_answer(months="3月・9月"))
    assert parsed["judgment"] == "あり"
    assert parsed["desc"] == "クオカード1,000円分（100株以上）"
    assert parsed["months"] == [3, 9]
    assert parsed["url"] == "https://example.co.jp/ir/benefit/"
    assert parsed["conflict"] is None


def test_parse_answer_unknown_fields():
    parsed = bf.parse_answer(_answer(
        judgment="確認できず", desc="不明", months="不明", url="不明",
        reason="公式ページが見つかりませんでした"))
    assert parsed["judgment"] == "確認できず"
    assert parsed["desc"] is None
    assert parsed["months"] is None
    assert parsed["url"] is None
    assert "見つかりません" in parsed["reason"]


def test_parse_answer_unparseable_raises():
    with pytest.raises(ValueError):
        bf.parse_answer("よく分かりませんでした")
    with pytest.raises(ValueError):
        bf.parse_answer("")


def test_parse_answer_rejects_blocked_aggregator_url():
    with pytest.raises(ValueError):
        bf.parse_answer(_answer(url="https://kabutan.jp/stock/benefit"))


def test_parse_answer_rejects_bad_month_and_url():
    with pytest.raises(ValueError):
        bf.parse_answer(_answer(months="13月"))
    with pytest.raises(ValueError):
        bf.parse_answer(_answer(url="javascript:alert(1)"))


def test_messages_require_official_page_only():
    stock = {"code": "1111", "name": "テスト銘柄",
             "benefit_status": "未設定", "benefit_desc": None,
             "benefit_record_months": [], "benefit_official_url": None}
    joined = "\n".join(
        m["content"] for m in bf.build_messages(stock))
    assert "公式" in joined
    assert "集約" in joined
    assert "見つからなかっただけでは「なし」にしない" in joined
    assert "入力済み" in joined


# ---------------------------------------------------------------- 対象

def test_targets_exclude_none_abolished_and_complete(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="あり", desc="内容", months=[3],
                url=None)                       # URL空欄 → 対象
    _seed_stock(db, "2222", status="未設定")     # 全空欄 → 対象
    _seed_stock(db, "3333", status="なし")       # なし → 対象外
    _seed_stock(db, "4444", status="廃止", desc="旧内容", months=[3],
                url=None)                       # 廃止 → 対象外
    _seed_stock(db, "5555", status="あり", desc="内容", months=[3],
                url="https://example.co.jp/")   # 全部入り → 対象外
    _seed_stock(db, "6666", status=None)         # 優待行なし（保有）→ 対象
    with bf.db() as conn:
        codes = [s["code"] for s in bf.target_stocks(conn)]
        assert bf.target_count(conn) == 3
    assert codes == ["1111", "2222", "6666"]


# ---------------------------------------------------------------- 実行

def test_run_fills_only_empty_fields_and_keeps_value(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="あり", desc="入力済みの内容",
                months=[3], url=None, value=5000)
    _seed_stock(db, "2222", status="未設定", value=None)
    latest = _run_with_answers(db, {
        "1111": _answer(desc="別の言い回しの内容", months="3月"),
        "2222": _answer(months="6月・12月",
                        url="https://example.co.jp/benefit2/"),
    })
    assert latest["status"] == "succeeded"
    assert latest["summary"]["更新成功"] == 2
    row1 = _benefit(db, "1111")
    assert row1["benefit_desc"] == "入力済みの内容"  # 上書きしない
    assert row1["benefit_record_months"] == [3]
    assert row1["benefit_official_url"] == \
        "https://example.co.jp/ir/benefit/"
    assert float(row1["benefit_value"]) == 5000  # 体感額は触らない
    row2 = _benefit(db, "2222")
    assert row2["benefit_status"] == "あり"
    assert row2["benefit_desc"] == "クオカード1,000円分（100株以上）"
    assert row2["benefit_record_months"] == [6, 12]
    assert row2["benefit_value"] is None  # 体感額はAIで埋めない
    items = {i["code"]: i for i in latest["items"]}
    assert items["1111"]["result"] == "更新成功"
    assert items["1111"]["filled_fields"] == "公式優待ページURL"
    assert items["2222"]["filled_fields"] == \
        "優待・優待内容・権利確定月・公式優待ページURL"
    # 埋まった銘柄は次回の対象から外れる
    with bf.db() as conn:
        assert bf.target_count(conn) == 0


def test_run_none_judgment_only_when_confirmed(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    _seed_stock(db, "2222", status="未設定")
    latest = _run_with_answers(db, {
        "1111": _answer(judgment="なし", desc="不明", months="不明",
                        url="https://example.co.jp/ir/",
                        reason="公式IRページに優待制度が無いと明記"),
        "2222": _answer(judgment="確認できず", desc="不明", months="不明",
                        url="不明", reason="公式ページが見つかりません"),
    })
    assert _benefit(db, "1111")["benefit_status"] == "なし"
    assert _benefit(db, "1111")["benefit_official_url"] is None
    assert _benefit(db, "2222")["benefit_status"] == "未設定"
    items = {i["code"]: i for i in latest["items"]}
    assert items["1111"]["result"] == "なしと判定"
    assert items["2222"]["result"] == "確認できず"
    # 確認できずは次回も対象、なしは対象外
    with bf.db() as conn:
        assert [s["code"] for s in bf.target_stocks(conn)] == ["2222"]


def test_run_conflict_does_not_overwrite_but_fills_empty(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="あり", desc="入力済みの内容",
                months=[3], url=None)
    latest = _run_with_answers(db, {
        "1111": _answer(months="9月",
                        conflict="権利確定月は公式ページでは9月です"),
    })
    row = _benefit(db, "1111")
    assert row["benefit_record_months"] == [3]  # 上書きしない
    assert row["benefit_official_url"] == \
        "https://example.co.jp/ir/benefit/"     # 空欄は埋める
    item = latest["items"][0]
    assert item["result"] == "要確認"
    assert item["benefit_record_months"] == [9]  # 公式の値を出す
    assert "9月" in item["detail"]


def test_run_none_conflicting_with_existing_is_needs_check(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="あり", desc="内容", months=[3],
                url=None)
    latest = _run_with_answers(db, {
        "1111": _answer(judgment="なし", desc="不明", months="不明",
                        url="不明", reason="優待廃止と明記"),
    })
    assert _benefit(db, "1111")["benefit_status"] == "あり"
    assert latest["items"][0]["result"] == "要確認"


def test_run_isolates_failure_and_all_fail_marks_run_failed(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    _seed_stock(db, "2222", status="未設定")
    latest = _run_with_answers(db, {
        "1111": RuntimeError("APIに接続できませんでした"),
        "2222": _answer(),
    })
    assert latest["status"] == "succeeded"
    assert latest["done_count"] == 2
    items = {i["code"]: i for i in latest["items"]}
    assert items["1111"]["result"] == "取得できず"
    assert "接続できません" in items["1111"]["detail"]
    assert items["2222"]["result"] == "更新成功"

    latest2 = _run_with_answers(db, {
        "1111": RuntimeError("APIに接続できませんでした"),
    })
    assert latest2["status"] == "failed"
    assert latest2["error"]


def test_start_rejects_no_target_no_connection_and_running(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="なし")
    _seed_connection(db)
    with bf.db() as conn:
        with pytest.raises(bf.BenefitFetchError) as e:
            bf.start_benefit_fetch(conn)
    assert "対象の銘柄はありません" in str(e.value)

    _seed_stock(db, "2222", status="未設定")
    with bf.db() as conn:
        with pytest.raises(bf.BenefitFetchError):
            bf.start_benefit_fetch(conn, connection_id=99999)
    disabled_id = _seed_connection(db, name="接続B", tools_enabled=False)
    with bf.db() as conn:
        with pytest.raises(bf.BenefitFetchError):
            bf.start_benefit_fetch(conn, connection_id=disabled_id)
        run = bf.start_benefit_fetch(conn)
        with pytest.raises(bf.BenefitFetchError):
            bf.start_benefit_fetch(conn)
    assert run["total_count"] == 1


def test_start_without_enabled_connection(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    _seed_connection(db, tools_enabled=False)
    with bf.db() as conn:
        with pytest.raises(bf.BenefitFetchError) as e:
            bf.start_benefit_fetch(conn)
    assert "Webの情報を参照する" in str(e.value)


# ---------------------------------------------------------------- 画面/API

def test_data_page_shows_section_and_results(client, db):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    _seed_connection(db)
    _seed_connection(db, name="接続B", tools_enabled=False)
    html = client.get("/data").text
    assert "AIでの優待情報取得" in html
    assert "公式ページから空欄だけを埋めます。" not in html
    assert "現在の対象：" not in html
    assert 'id="benefit-fetch-target" hidden></span>' in html
    assert "使用するAI" in html
    assert "優待情報を取得する" in html
    assert "Webの情報を参照しないため選択できません" in html
    assert html.index("AIでの優待情報取得") < html.index("データ取得結果")
    assert "まだ実行されていません" in html


def test_data_page_zero_targets_disables_button(client, db):
    seed_settings(db)
    _seed_stock(db, "1111", status="なし")
    _seed_connection(db)
    html = client.get("/data").text
    assert "対象の銘柄はありません" in html
    assert "公式ページから空欄だけを埋めます。" not in html
    assert "現在の対象：" not in html
    assert 'id="benefit-fetch-btn" disabled' in html


def test_api_latest_and_create_conflict(client, db, monkeypatch):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    conn_id = _seed_connection(db)
    body = client.get("/api/v1/ai-benefit-fetches/latest").json()
    assert body["status"] == "never_run"
    assert body["target_count"] == 1

    # 実行本体は差し替えて、開始と二重開始の拒否だけを見る
    from app.routes import ai_benefit_fetches as routes
    monkeypatch.setattr(routes, "run_benefit_fetch", lambda run_id: None)
    created = client.post(
        "/api/v1/ai-benefit-fetches", json={"connection_id": conn_id})
    assert created.status_code == 201
    again = client.post(
        "/api/v1/ai-benefit-fetches", json={"connection_id": conn_id})
    assert again.status_code == 409
    body = client.get("/api/v1/ai-benefit-fetches/latest").json()
    assert body["status"] == "running"
    assert body["total_count"] == 1
    html = client.get("/data").text
    assert "優待情報を取得中です" in html
    assert "0／1銘柄 完了" in html


def test_completed_results_rendered_on_page(client, db):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    latest = _run_with_answers(db, {"1111": _answer()})
    assert latest["summary"]["更新成功"] == 1
    html = client.get("/data").text
    assert "前回の実行：" in html
    assert "更新成功 1銘柄" in html
    for col in ("銘柄コード", "銘柄名", "結果", "埋めた項目",
                "優待内容", "権利確定月", "公式優待ページ"):
        assert col in html
    assert "クオカード1,000円分（100株以上）" in html
    assert "3月" in html
    assert "https://example.co.jp/ir/benefit/" in html
    assert "対象の銘柄はありません" in html


def test_startup_closes_running_run(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    _seed_connection(db)
    with bf.db() as conn:
        bf.start_benefit_fetch(conn)
    from app.db import initialize_database
    with bf.db() as conn:
        initialize_database(conn)
        latest = bf.latest_benefit_fetch(conn)
    assert latest["status"] == "failed"
    assert "中断" in latest["error"]


def test_parse_answer_judgment_with_note():
    parsed = bf.parse_answer(_answer(judgment="あり（100株以上）"))
    assert parsed["judgment"] == "あり"
    parsed = bf.parse_answer(_answer(
        judgment="なし。公式ページに明記", desc="不明", months="不明",
        url="不明"))
    assert parsed["judgment"] == "なし"


def test_fetch_one_stock_uses_official_url_in_context():
    captured = {}

    def run_model(connection, messages):
        captured["messages"] = messages
        return _answer()

    stock = {"code": "1111", "name": "テスト銘柄",
             "benefit_status": "あり", "benefit_desc": "内容",
             "benefit_record_months": [3],
             "benefit_official_url": "https://example.co.jp/ir/benefit/"}
    parsed = bf.fetch_one_stock(CONNECTION, stock, run_model=run_model)
    assert parsed["judgment"] == "あり"
    joined = "\n".join(m["content"] for m in captured["messages"])
    assert "https://example.co.jp/ir/benefit/" in joined
    assert "3月" in joined


def test_run_does_not_fill_when_status_changed_to_none(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    _seed_connection(db)
    with bf.db() as conn:
        run = bf.start_benefit_fetch(conn)
    def fetch_one(connection, stock, today):
        # モデル確認中に手で「なし」に変えた想定
        with bf.db() as conn:
            conn.execute(
                "UPDATE benefits SET benefit_status = 'なし'"
                " WHERE code = '1111'")
            conn.commit()
        return bf.parse_answer(_answer())

    bf.run_benefit_fetch(run["id"], fetch_one=fetch_one)
    row = _benefit(db, "1111")
    assert row["benefit_status"] == "なし"
    assert row["benefit_desc"] is None
    with bf.db() as conn:
        latest = bf.latest_benefit_fetch(conn)
    assert latest["items"][0]["result"] == "要確認"


def test_run_with_deleted_connection_fails(db):
    seed_settings(db)
    _seed_stock(db, "1111", status="未設定")
    conn_id = _seed_connection(db)
    with bf.db() as conn:
        run = bf.start_benefit_fetch(conn)
    db.execute("DELETE FROM ai_connections WHERE id = %s", (conn_id,))
    db.commit()
    bf.run_benefit_fetch(run["id"])
    with bf.db() as conn:
        latest = bf.latest_benefit_fetch(conn)
    assert latest["status"] == "failed"
    assert "モデル接続が削除" in latest["error"]


def test_run_unknown_run_id_is_noop(db):
    seed_settings(db)
    bf.run_benefit_fetch(99999)
    with bf.db() as conn:
        assert bf.latest_benefit_fetch(conn) is None


def test_run_model_uses_tool_loop_with_medium(monkeypatch):
    captured = {}

    def fake_post_chat(connection, messages, tools=None, timeout=None,
                       is_cancelled=None, extra_params=None):
        captured["tools"] = [t["function"]["name"] for t in tools]
        captured["extra_params"] = extra_params
        return {"choices": [{"message": {"content": _answer()}}]}

    monkeypatch.setattr(bf, "_post_chat", fake_post_chat)
    stock = {"code": "1111", "name": "テスト銘柄",
             "benefit_status": "未設定", "benefit_desc": None,
             "benefit_record_months": [], "benefit_official_url": None}
    answer = bf._run_model(dict(CONNECTION), bf.build_messages(stock))
    assert "判定：あり" in answer
    assert captured["tools"] == ["web_search", "web_fetch"]
    assert captured["extra_params"] == {"reasoning_effort": "medium"}
