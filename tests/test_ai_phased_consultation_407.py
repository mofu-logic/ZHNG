"""Issue #407: 相談フローのフェーズ分離。Issue #472 で計画を抜いた。

仕様の正典は Issue #407 のコメント（2026-12-14 の確定設計）と
Issue #472「計画フェーズを抜く」（会話で決定）。
本テストで固定する契約:

1. 接続ごとのトグル ``phase_separation_enabled``（既定OFF）。
   作成・更新・取得APIで往復し、更新で省略した場合は既存値を
   保持する。設定画面の接続ダイアログにトグルが出て、計画を
   前提にした旧ラベルは出ない。
2. トグルONの実行は収集（全ツール、往復上限は接続設定）→
   計算（calculate のみ）→執筆（ツールなし）の順でアプリが
   制御する。計画フェーズは無く、計画は作られない。収集は
   スキルの手順に沿って集め、計算は収集結果から必要な計算を
   拾い、執筆は収集結果と計算結果（式と結果）をもとに
   スキルの手順で分析を執筆し、執筆した結果をもとに追加の
   要望への見解を述べる。計算・執筆の入力に計画は含まれない。
3. ゲート: 収集・計算の往復上限到達や、計算が1件も実行され
   なかった場合は、不足を明示して次へ進む（相談は失敗に
   しない）。計画項目との照合ゲートは無い。
4. 執筆でツール呼び出しが返れば再送救済（ツールなし・明示
   指示付き1回）へ進む。
5. 「Webの情報を参照する」OFFでもトグルONなら段階を分け、
   収集はツールなし、計算は calculate のみ使える。
6. 相談記録にフェーズ分離の有効／無効・収集結果・計算一覧の
   控えが残り、接続を後から変えても書き換わらない。新規相談
   では計画の控え（plan_text）は作られず、相談ページにも
   計画は出ない。既存相談に残る計画の控えは従来どおり
   折りたたみで表示され、APIでも返る。
7. 実行中の段階表示（収集中／計算中／執筆中）が銘柄詳細の
   履歴と相談ページの両方に出る。段階分離でない実行中は
   従来どおり「回答作成中」。
8. ログには段階の遷移（IDと段階のみ）を残し、収集結果・
   回答の本文は含めない。
9. フェーズ分離OFFは従来の単一フローで、段階の遷移は無い。
"""

import json
import time
import types

import httpx
import pytest

from conftest import seed_settings, seed_stock_holding

CONN_URL = "/api/v1/ai-connections"
SKILL_URL = "/api/v1/ai-skills"
CONSULT_URL = "/api/v1/ai-consultations"
ENDPOINT = "https://ai.example.test/v1"
MODEL = "fake-model-1"
CODE = "9999"

LEGACY_PLAN_TEXT = "既存計画マーカー 調べること: 配当。計算すること: 利回り"
COLLECT_TEXT = "収集マーカー 配当は40円と分かった"
CALC_SUMMARY = "計算マーカー 利回りは4%です"
ANSWER_TEXT = "## 結論\n\n執筆マーカー 保有継続が妥当です。\n"
SKILL_MD = (
    "---\nname: phased-skill\ndescription: テスト用スキル\n---\n\n"
    "# 分析手順\n\nスキル本文マーカーに従って分析してください。\n"
)
ALL_TOOL_NAMES = {"web_search", "web_fetch", "read_result", "calculate",
                  "get_jgb_10y_yield", "get_edinet_financial_series"}


def _answer_payload(text):
    return {"choices": [{"message": {"role": "assistant",
                                     "content": text}}]}


def _tool_payload(name, arguments, call_id="call_1"):
    return {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(arguments)},
        }],
    }}]}


def _tool_names(tools):
    return [(t.get("function") or {}).get("name") for t in tools or []]


def _messages_text(messages):
    return "\n".join(str(m.get("content") or "") for m in messages)


# ------------------------------------------------------------ unit harness

@pytest.fixture()
def run_phased(monkeypatch):
    """responder(call_no, tools, messages) で応答を脚本化して実行する。"""
    import app.core.ai_consultation as mod
    import app.core.ai_tools as ai_tools

    monkeypatch.setattr(
        mod, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    events = []
    monkeypatch.setattr(
        mod, "emit_event",
        lambda name, **kw: events.append((name, kw)))
    monkeypatch.setattr(
        ai_tools, "emit_event", lambda name, **kw: None)

    def _run(responder, *, tools_enabled=True, max_tool_rounds=None,
             phased=True):
        calls = []
        phases = []
        collected = []
        calculations = []

        def fake_timed(connection, messages, stats, tools=None,
                       timeout=None, is_cancelled=None):
            calls.append({"tools": tools, "messages": list(messages)})
            return responder(len(calls), tools, list(messages)), 0.1

        monkeypatch.setattr(mod, "_timed_post_chat", fake_timed)
        connection = {
            "endpoint": ENDPOINT, "api_key": "test-only-key-407",
            "model": MODEL, "timeout_seconds": 600,
        }
        answer, count = mod._run_with_tools(
            connection, [], 407, 1000.0, [0], mod._new_stats(),
            inputs={"skill_markdown": "スキルマーカー",
                    "context": "文脈マーカー", "request": "要望マーカー"},
            max_tool_rounds=max_tool_rounds, phased=phased,
            tools_enabled=tools_enabled,
            on_phase=phases.append, on_collected=collected.append,
            on_calculations=calculations.append)
        return types.SimpleNamespace(
            calls=calls, events=events, phases=phases, collected=collected,
            calculations=calculations, answer=answer, count=count)

    return _run


def _happy_responder(n, tools, messages):
    if n == 1:
        return _answer_payload(COLLECT_TEXT)
    if n == 2:
        return _tool_payload(
            "calculate", {"expression": "40/1000*100"},
            call_id="call_calc")
    if n == 3:
        return _answer_payload(CALC_SUMMARY)
    return _answer_payload(ANSWER_TEXT)


def test_phased_flow_order_tools_and_context(run_phased):
    run = run_phased(_happy_responder)
    assert run.answer == ANSWER_TEXT
    assert len(run.calls) == 4, len(run.calls)
    # 収集から始まる。計画の生成は無く、どの入力にも計画は無い
    for call in run.calls:
        assert "計画" not in _messages_text(call["messages"])
    # 収集: 全ツール。スキルの手順に沿って集める指示が入る
    assert set(_tool_names(run.calls[0]["tools"])) == ALL_TOOL_NAMES
    collect_req = _messages_text(run.calls[0]["messages"])
    assert "今は収集の段階です" in collect_req
    assert "スキルの手順" in collect_req
    assert "スキルマーカー" in collect_req
    # 計算: calculate のみ。収集結果が文脈に入る
    assert _tool_names(run.calls[1]["tools"]) == ["calculate"]
    assert _tool_names(run.calls[2]["tools"]) == ["calculate"]
    assert COLLECT_TEXT in _messages_text(run.calls[1]["messages"])
    # 執筆: ツールなし。収集結果と計算結果（式と結果）と要望が入る
    assert not run.calls[3]["tools"]
    write_req = _messages_text(run.calls[3]["messages"])
    assert COLLECT_TEXT in write_req
    assert "40/1000*100" in write_req and "4" in write_req
    assert "要望マーカー" in write_req
    assert "執筆した結果をもとに、追加の要望への見解" in write_req
    # 段階・収集結果・計算一覧のコールバック
    assert run.phases == ["collecting", "calculating", "writing"]
    assert run.collected == [COLLECT_TEXT]
    assert run.calculations
    assert "40/1000*100 = 4" in run.calculations[-1]
    assert run.count == 1


def test_phased_collect_limit_notes_shortage_and_continues(run_phased):
    def responder(n, tools, messages):
        if n == 1:
            return _tool_payload(
                "calculate", {"expression": "1+1"}, call_id="call_c")
        if n == 2:
            return _answer_payload(CALC_SUMMARY)
        return _answer_payload(ANSWER_TEXT)

    run = run_phased(responder, max_tool_rounds=1)
    assert run.answer == ANSWER_TEXT
    write_req = _messages_text(run.calls[-1]["messages"])
    assert "不足" in write_req and "収集" in write_req
    # 不足の明示は計画項目との照合ではない
    assert "計画" not in write_req


def test_phased_no_calculation_notes_shortage_and_continues(run_phased):
    def responder(n, tools, messages):
        if n == 1:
            return _answer_payload(COLLECT_TEXT)
        if n == 2:
            return _answer_payload("計算は不要と判断しました")
        return _answer_payload(ANSWER_TEXT)

    run = run_phased(responder)
    assert run.answer == ANSWER_TEXT
    assert run.calculations
    assert "不足" in run.calculations[-1]
    write_req = _messages_text(run.calls[-1]["messages"])
    assert "不足" in write_req


def test_phased_writing_tool_call_uses_final_retry(run_phased):
    def responder(n, tools, messages):
        if n == 4:
            return _tool_payload(
                "web_search", {"query": "配当"}, call_id="call_w")
        if n == 5:
            return _answer_payload(ANSWER_TEXT)
        return _happy_responder(n, tools, messages)

    run = run_phased(responder)
    assert run.answer == ANSWER_TEXT
    assert len(run.calls) == 5
    assert not run.calls[4]["tools"]
    retry_req = _messages_text(run.calls[4]["messages"])
    assert "ツールはもう使えません" in retry_req


def test_non_phased_flow_unchanged(run_phased):
    """フェーズ分離OFFは従来の単一フローで、段階遷移は無い。"""
    def responder(n, tools, messages):
        return _answer_payload(ANSWER_TEXT)

    run = run_phased(responder, phased=False)
    assert run.answer == ANSWER_TEXT
    assert len(run.calls) == 1
    assert run.phases == []
    phase_events = [kw for name, kw in run.events
                    if name == "ai_consultation.phase"]
    assert phase_events == []


def test_phased_without_web_tools_still_calculates(run_phased):
    run = run_phased(_happy_responder, tools_enabled=False)
    assert run.answer == ANSWER_TEXT
    assert not run.calls[0]["tools"]  # 収集はツールなし
    assert _tool_names(run.calls[1]["tools"]) == ["calculate"]


def test_phased_phase_events_have_no_body(run_phased):
    run = run_phased(_happy_responder)
    phase_events = [kw for name, kw in run.events
                    if name == "ai_consultation.phase"]
    assert [kw["phase"] for kw in phase_events] == [
        "collecting", "calculating", "writing"]
    dump = json.dumps(run.events, ensure_ascii=False, default=str)
    assert COLLECT_TEXT not in dump
    assert ANSWER_TEXT not in dump



# ------------------------------------------------------------ integration

class _FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self.headers = {"content-type": "application/json"}
        self._payload = payload
        self.text = json.dumps(payload)

    # ストリーミング化（#470）: JSON を返す接続先の形。
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b""

    def close(self):
        pass

    def json(self):
        return self._payload


@pytest.fixture()
def scripted_ai(monkeypatch):
    """収集→計算→計算まとめ→執筆の脚本で応答するフェイクAPI。"""
    requests = []
    script = [
        _answer_payload(COLLECT_TEXT),
        _tool_payload("calculate", {"expression": "40/1000*100"},
                      call_id="call_calc"),
        _answer_payload(CALC_SUMMARY),
        _answer_payload(ANSWER_TEXT),
    ]

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None, headers=None, **k):
            requests.append(json)
            return _FakeResponse(script[len(requests) - 1])

        def stream(self, method, url, json=None, headers=None, **k):
            # ストリーミング化（#470）: JSON 応答の接続先として返す
            return self.post(url, json=json, headers=headers)

        def close(self):
            pass

        def get(self, url, headers=None, **k):
            return _FakeResponse({"data": [{"id": MODEL}]})

    monkeypatch.setattr(httpx, "Client", FakeClient)
    return requests


def _create_connection(client, **overrides):
    payload = {"name": "テスト接続", "endpoint": ENDPOINT,
               "model": MODEL}
    payload.update(overrides)
    r = client.post(CONN_URL, json=payload)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _wait_terminal(client, cid, tries=100):
    for _ in range(tries):
        r = client.get(f"{CONSULT_URL}/{cid}")
        assert r.status_code == 200, r.text
        if r.json()["status"] in ("succeeded", "failed"):
            return r.json()
        time.sleep(0.05)
    raise AssertionError("相談が終端状態になりません")


def test_connection_toggle_roundtrip(client, db):
    conn = _create_connection(client)
    assert conn["phase_separation_enabled"] is False
    conn = _create_connection(
        client, name="段階接続", tools_enabled=True,
        phase_separation_enabled=True)
    assert conn["phase_separation_enabled"] is True
    # 更新で省略したら保持、明示的に false ならOFFになる
    r = client.put(f"{CONN_URL}/{conn['id']}", json={
        "name": "段階接続", "endpoint": ENDPOINT, "model": MODEL})
    assert r.status_code == 200, r.text
    assert r.json()["phase_separation_enabled"] is True
    r = client.put(f"{CONN_URL}/{conn['id']}", json={
        "name": "段階接続", "endpoint": ENDPOINT, "model": MODEL,
        "phase_separation_enabled": False})
    assert r.json()["phase_separation_enabled"] is False


def test_settings_dialog_shows_toggle(client, db):
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.text
    assert 'name="phase_separation_enabled"' in r.text
    # 計画を前提にした旧ラベルは出ない（新ラベルの文言は固定しない）
    assert "計画・計算の段階を分ける" not in r.text


def test_phased_consultation_end_to_end(client, db, scripted_ai):
    seed_stock_holding(db, code=CODE)
    seed_settings(db)
    conn = _create_connection(
        client, tools_enabled=True, phase_separation_enabled=True)
    r = client.post(SKILL_URL, json={"markdown": SKILL_MD})
    skill = r.json()
    r = client.post(CONSULT_URL, json={
        "code": CODE, "skill_id": skill["id"],
        "connection_id": conn["id"], "request": ""})
    assert r.status_code in (200, 201), r.text
    done = _wait_terminal(client, r.json()["id"])
    assert done["status"] == "succeeded", done
    assert "執筆マーカー" in done["answer"]
    assert done["phase_separation_enabled"] is True
    assert not done["plan_text"]
    assert done["collection_text"] == COLLECT_TEXT
    assert "40/1000*100 = 4" in done["calculation_text"]
    assert len(scripted_ai) == 4
    # 相談ページに収集結果と計算一覧が折りたたみで出て、計画は出ない
    page = client.get(f"/consultations/{done['id']}")
    assert page.status_code == 200
    assert "<summary>計画</summary>" not in page.text
    assert "<summary>収集結果</summary>" in page.text
    assert COLLECT_TEXT in page.text
    assert "<summary>計算の一覧</summary>" in page.text
    assert "40/1000*100 = 4" in page.text
    # 接続を後からOFFにしても控えは書き換わらない
    client.put(f"{CONN_URL}/{conn['id']}", json={
        "name": "テスト接続", "endpoint": ENDPOINT, "model": MODEL,
        "phase_separation_enabled": False})
    again = client.get(f"{CONSULT_URL}/{done['id']}").json()
    assert again["phase_separation_enabled"] is True
    # ログに収集結果・回答本文が含まれない
    rows = db.execute("SELECT * FROM app_logs").fetchall()
    dump = json.dumps(
        [{"body": r["body"], "attributes": r["attributes"]}
         for r in rows], ensure_ascii=False, default=str)
    assert "ai_consultation.phase" in dump
    assert COLLECT_TEXT not in dump
    assert "執筆マーカー" not in dump


def _insert_running(db, *, phased, phase):
    seed_stock_holding(db, code=CODE)
    conn = db.execute(
        "INSERT INTO ai_connections(name, endpoint, model)"
        " VALUES ('接続', %s, %s) RETURNING id",
        (ENDPOINT, MODEL)).fetchone()
    skill = db.execute(
        "INSERT INTO ai_skills(markdown) VALUES (%s) RETURNING id",
        (SKILL_MD,)).fetchone()
    row = db.execute(
        "INSERT INTO ai_consultations"
        "(code, skill_id, skill_name, skill_markdown, connection_id,"
        " connection_name, model, context, request, status,"
        " phase_separation_enabled, current_phase)"
        " VALUES (%s, %s, 'phased-skill', %s, %s, '接続', %s,"
        " '文脈', '', 'running', %s, %s) RETURNING id",
        (CODE, skill["id"], SKILL_MD, conn["id"], MODEL,
         phased, phase)).fetchone()
    db.commit()
    return row["id"]


def test_running_stage_label_in_history_and_page(client, db):
    cid = _insert_running(db, phased=True, phase="calculating")
    rows = client.get(f"/stocks/{CODE}/ai-consultations/rows")
    assert rows.status_code == 200
    assert "計算中" in rows.text
    page = client.get(f"/consultations/{cid}")
    assert page.status_code == 200
    assert "計算中" in page.text


def test_running_without_phases_keeps_existing_label(client, db):
    _insert_running(db, phased=False, phase=None)
    rows = client.get(f"/stocks/{CODE}/ai-consultations/rows")
    assert "回答作成中" in rows.text


def test_phased_calculate_limit_notes_shortage(run_phased, monkeypatch):
    import app.core.ai_consultation as mod

    monkeypatch.setattr(mod, "MAX_FINAL_CALCULATE_ROUNDS", 1)

    def responder(n, tools, messages):
        if n == 1:
            return _answer_payload(COLLECT_TEXT)
        if n == 2:
            return _tool_payload(
                "calculate", {"expression": "1+1"}, call_id="call_c")
        return _answer_payload(ANSWER_TEXT)

    run = run_phased(responder)
    assert run.answer == ANSWER_TEXT
    assert "不足" in run.calculations[-1]
    assert "計算の往復上限" in run.calculations[-1]
    assert "計画" not in run.calculations[-1]


def test_existing_consultation_plan_still_displayed(client, db):
    """計画フェーズ廃止前に作られた相談の計画の控えは表示が壊れない。"""
    seed_stock_holding(db, code=CODE)
    row = db.execute(
        "INSERT INTO ai_consultations"
        "(code, skill_name, skill_markdown, connection_name, model,"
        " context, request, answer, elapsed_seconds, status,"
        " phase_separation_enabled, plan_text, collection_text,"
        " calculation_text)"
        " VALUES (%s, 'phased-skill', %s, '接続', %s, '文脈', '', %s,"
        " 1.5, 'succeeded', %s, %s, %s, %s) RETURNING id",
        (CODE, SKILL_MD, MODEL, ANSWER_TEXT, True,
         LEGACY_PLAN_TEXT, COLLECT_TEXT, "40/1000*100 = 4"),
    ).fetchone()
    db.commit()
    cid = row["id"]
    got = client.get(f"{CONSULT_URL}/{cid}")
    assert got.status_code == 200, got.text
    assert got.json()["plan_text"] == LEGACY_PLAN_TEXT
    page = client.get(f"/consultations/{cid}")
    assert page.status_code == 200
    assert "<summary>計画</summary>" in page.text
    assert LEGACY_PLAN_TEXT in page.text
    assert "<summary>収集結果</summary>" in page.text
    assert "<summary>計算の一覧</summary>" in page.text
