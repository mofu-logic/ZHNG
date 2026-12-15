"""Issue #466: AI相談の停止（取消）バックエンド。

固定する契約:
1. POST /api/v1/ai-consultations/{id}/cancel は実行中の相談を
   「取消」（status=cancelled）として即時に確定し、回答は捨てる。
   実行中でない相談は 409（理由付き）、存在しない相談は 404。
2. 取消は状態を変える操作としてログに記録され、回答本文・文脈は
   ログに含めない。
3. 実行側はフェーズ・ラウンドの境目で取消を検知して止まり、
   結果で取消を上書きしない（完了・失敗の確定は実行中の行だけ）。
4. 取消した相談は削除できる。状態表示は「取消」。
"""

import json
import types

import pytest

from conftest import seed_stock_holding

CONSULT_URL = "/api/v1/ai-consultations"
CODE = "9999"
ANSWER_MARKER = "取消テスト回答本文マーカー"
CONTEXT_MARKER = "取消テスト文脈マーカー"


def _insert_consultation(db, status, skill_name="取消テストスキル",
                         answer=ANSWER_MARKER, connection_id=None):
    row = db.execute(
        "INSERT INTO ai_consultations(code, skill_name, skill_markdown,"
        " connection_id, connection_name, model, context, request,"
        " answer, elapsed_seconds, status, error)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (CODE, skill_name, "スキル本文", connection_id, "テスト接続",
         "fake-model-1", CONTEXT_MARKER, "要望テキスト", answer, 1.5,
         status, None),
    ).fetchone()
    db.commit()
    return row["id"]


def _get_row(db, cid):
    return db.execute(
        "SELECT * FROM ai_consultations WHERE id = %s", (cid,),
    ).fetchone()


# ------------------------------------------------------------ 取消API

def test_cancel_running_consultation(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "running")
    r = client.post(f"{CONSULT_URL}/{cid}/cancel")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "cancelled"
    assert body["answer"] is None
    row = _get_row(db, cid)
    assert row["status"] == "cancelled"
    assert row["answer"] is None
    assert row["error"] is None
    # 取消までの所要時間が記録される
    assert row["elapsed_seconds"] is not None
    assert row["elapsed_seconds"] >= 0


@pytest.mark.parametrize("status", ["succeeded", "failed", "cancelled"])
def test_cancel_non_running_is_conflict(client, db, status):
    seed_stock_holding(db)
    cid = _insert_consultation(db, status)
    r = client.post(f"{CONSULT_URL}/{cid}/cancel")
    assert r.status_code == 409, r.text
    assert "取り消しできませんでした" in r.json()["detail"]
    assert _get_row(db, cid)["status"] == status


def test_cancel_missing_is_404(client, db):
    seed_stock_holding(db)
    r = client.post(f"{CONSULT_URL}/999999/cancel")
    assert r.status_code == 404, r.text


def test_cancel_is_logged_without_answer(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "running")
    r = client.post(f"{CONSULT_URL}/{cid}/cancel")
    assert r.status_code == 200, r.text
    logs = db.execute(
        "SELECT * FROM app_logs WHERE body = %s",
        ("ai_consultation.cancelled",),
    ).fetchall()
    assert logs, "取消のログがありません"
    text = json.dumps([dict(row) for row in logs], default=str)
    assert str(cid) in text
    assert ANSWER_MARKER not in text
    assert CONTEXT_MARKER not in text


def test_cancelled_consultation_can_be_deleted(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "cancelled")
    r = client.delete(f"{CONSULT_URL}/{cid}")
    assert r.status_code == 204, r.text
    assert _get_row(db, cid) is None


def test_cancelled_status_label_and_history_delete(client, db):
    seed_stock_holding(db)
    _insert_consultation(db, "cancelled", skill_name="取消済みスキル")
    r = client.get(f"/stocks/{CODE}/ai-consultations/rows")
    assert r.status_code == 200, r.text
    assert "取消" in r.text
    assert "取消済みスキル" in r.text
    assert "削除" in r.text


# ------------------------------------------------- 実行側の境目検知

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


@pytest.fixture()
def runner_env(monkeypatch):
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
    return types.SimpleNamespace(mod=mod, events=events,
                                 monkeypatch=monkeypatch)


def _run_with(runner_env, responder, *, is_cancelled, phased=False):
    mod = runner_env.mod
    calls = []

    def fake_timed(connection, messages, stats, tools=None, timeout=None, is_cancelled=None):
        calls.append(list(messages))
        return responder(len(calls)), 0.1

    runner_env.monkeypatch.setattr(mod, "_timed_post_chat", fake_timed)
    connection = {
        "endpoint": "https://ai.example.test/v1",
        "api_key": "test-only-key-466", "model": "fake-model-1",
        "timeout_seconds": 600,
    }
    messages = [
        {"role": "system", "content": "指示マーカー"},
        {"role": "user", "content": "文脈マーカー"},
    ]
    return calls, lambda: mod._run_with_tools(
        connection, messages, 466, 1000.0, [0], mod._new_stats(),
        phased=phased, tools_enabled=True, is_cancelled=is_cancelled)


def test_runner_stops_before_first_generation_when_cancelled(runner_env):
    calls, run = _run_with(
        runner_env, lambda n: _answer_payload("回答"),
        is_cancelled=lambda: True)
    with pytest.raises(runner_env.mod.ConsultationCancelled):
        run()
    assert calls == []


def test_runner_stops_at_round_boundary_after_tool_call(runner_env):
    state = {"cancelled": False}

    def responder(n):
        state["cancelled"] = True
        return _tool_payload("calculate", {"expression": "1+1"})

    calls, run = _run_with(
        runner_env, responder,
        is_cancelled=lambda: state["cancelled"])
    with pytest.raises(runner_env.mod.ConsultationCancelled):
        run()
    # 1ラウンド目の生成だけで止まり、次の生成へ進まない
    assert len(calls) == 1


def test_runner_discards_answer_when_cancelled_during_generation(
        runner_env):
    state = {"cancelled": False}

    def responder(n):
        state["cancelled"] = True
        return _answer_payload("捨てられる回答")

    calls, run = _run_with(
        runner_env, responder,
        is_cancelled=lambda: state["cancelled"])
    with pytest.raises(runner_env.mod.ConsultationCancelled):
        run()
    assert len(calls) == 1


def test_phased_runner_stops_between_phases(runner_env):
    state = {"cancelled": False}

    def responder(n):
        state["cancelled"] = True
        return _answer_payload("収集マーカー")

    calls, run = _run_with(
        runner_env, responder, phased=True,
        is_cancelled=lambda: state["cancelled"])
    with pytest.raises(runner_env.mod.ConsultationCancelled):
        run()
    assert len(calls) == 1


# ------------------------------------------- run_consultation の確定

def test_run_consultation_does_not_overwrite_cancelled(
        client, db, monkeypatch):
    """生成中に取消されたら、回答を捨てて取消のままにする。"""
    import app.core.ai_consultation as mod

    seed_stock_holding(db)
    conn_row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled, phase_separation_enabled)"
        " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        ("テスト接続", "https://ai.example.test/v1",
         "test-only-key-466", "fake-model-1", False, False),
    ).fetchone()
    db.commit()
    cid = _insert_consultation(
        db, "running", answer=None, connection_id=conn_row["id"])
    events = []
    monkeypatch.setattr(
        mod, "emit_event",
        lambda name, **kw: events.append((name, kw)))

    def fake_timed(connection, messages, stats, tools=None, timeout=None, is_cancelled=None):
        # 生成中に利用者が停止ボタンを押した状況を再現する
        with mod.db() as conn:
            conn.execute(
                "UPDATE ai_consultations SET status = 'cancelled',"
                " answer = NULL WHERE id = %s", (cid,))
            conn.commit()
        return _answer_payload(ANSWER_MARKER), 0.1

    monkeypatch.setattr(mod, "_timed_post_chat", fake_timed)
    mod.run_consultation(cid)
    row = _get_row(db, cid)
    assert row["status"] == "cancelled"
    assert row["answer"] is None
    names = [name for name, _kw in events]
    assert "ai_consultation.completed" not in names
    assert "ai_consultation.failed" not in names
    assert "ai_consultation.stop_detected" in names
