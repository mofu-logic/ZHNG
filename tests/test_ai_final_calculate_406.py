"""Issue #406: AI相談の最終生成で calculate のみを使えるようにする。

仕様（Issue #406 本文、本テストで固定する契約）:

1. ツール有効時、ツール往復10回到達後の最終生成リクエストでは、
   ツール定義として ``calculate`` のみを渡す。``web_search`` /
   ``web_fetch`` / ``read_result`` は渡さない。通常ラウンドの
   ツール定義は従来どおり全件。
2. 最終生成で ``calculate`` が呼ばれたら実行され、結果がモデルへ
   返り、続く文章回答で成功確定する。実行は
   ``tool_calls_count``（ここでは ``_run_with_tools`` の戻り値）に
   数えられ、既存の ``ai_tool.calculate`` ログに記録される。
   最終フェーズの判別方法は実装判断のため、ログ属性の形は
   固定しない。
3. 最終フェーズ内の ``calculate`` 往復には上限がある（目安10回、
   具体値は実装判断）。上限到達後はツールなしの確定生成へ移る。
   本テストは上限の具体値を固定せず、「最終フェーズで
   calculate が少なくとも1回実行できること」「目安の2倍
   （20回）以内にツールなし生成へ移って終了すること」
   （無限往復しないこと）だけを定義する。
4. 最終生成が ``calculate`` 以外のツールコールを返したら、その
   ツールは実行されず、再送（#546: calculate のみ・明示指示
   付き）へ進む。再送の応答が文章であれば成功確定する。
5. 再送リクエストには calculate のみが渡る（#546。4 の
   テストでも確認する。従来経路については
   test_ai_final_retry_399.py が担保済み）。
6. ツールOFF時は従来と同一で、最終生成にも ``calculate`` は
   渡らない（test_ai_builtin_tools_379.py の
   test_execution_without_tools_sends_no_tools_and_succeeds が
   担保済みのため、ここでは重複させない）。
7. テキスト形式ツールコール（ヒーリング経路）でも、最終
   フェーズの ``calculate`` は実行され、``calculate`` 以外は
   実行されず再送へ進む（構造化経路と一致する）。

フェイク境界（契約）: ``_run_with_tools`` を直接呼び、API 呼び出し
（``_timed_post_chat``）と時刻をフェイクに差し替える
（test_ai_final_retry_399.py の deadline テストの流儀）。
ツール実行は実物の ``execute_tool`` を通し、``web_search`` の
実装置（``DDGS``）だけをフェイクにして実ネットワークを避ける。
``calculate`` は実物の評価器で計算する。DB は使わない。

Red の確認（想定）: 現行コードは最終生成をツールなしで行うため、
最終生成の tools が calculate のみであること、最終生成の
calculate（構造化／テキスト形式）が実行されること、上限後に
ツールなし生成へ移ること、最終生成の構造化 web_search が再送へ
進むことの各テストが、振る舞いの不一致で失敗する想定。
テキスト形式 web_search の再送テストは現行でも成立する
回帰ガードである（#399 の既存挙動が最終フェーズでも保たれる
ことの確認）。
"""

import json
import types

import pytest

QUERY = "1301 極洋 減価償却費 30億円"
FINAL_ANSWER = "## 結論\n\n計算結果は42です。\n"
RETRY_ANSWER = "## 結論（再送）\n\n集まった情報の範囲で回答します。\n"
DETERMINED_ANSWER = "## 結論（確定生成）\n\nツールなしで回答します。\n"
FINAL_EXPRESSION = "6*7"
ALL_TOOL_NAMES = {"web_search", "web_fetch", "read_result", "calculate",
                  "get_jgb_10y_yield", "get_edinet_financial_series",
                  "search_edinet_documents", "get_edinet_document"}


# ------------------------------------------------------------ payloads

def _answer_payload(text=FINAL_ANSWER):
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


def _text_call(name, arguments):
    params = "".join(
        f"<parameter={key}>\n{value}\n</parameter>\n"
        for key, value in arguments.items())
    return (
        "<tool_call>\n"
        f"<function={name}>\n"
        f"{params}"
        "</function>\n"
        "</tool_call>"
    )


def _tool_names(tools):
    return [(t.get("function") or {}).get("name") for t in tools or []]


# ------------------------------------------------------------ fake DDGS

class FakeDDGS:
    """ddgs の DDGS クラスのフェイク（クラス属性でテストが制御）。"""

    calls = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def text(self, query, max_results=None, **kwargs):
        FakeDDGS.calls.append(query)
        return [{"title": "検索結果", "href": "https://example.test/",
                 "body": "スニペット"}]


# ------------------------------------------------------------ harness

class Run:
    def __init__(self, calls, events, tool_events, answer, count):
        self.calls = calls            # [{tools, messages}, ...]
        self.events = events          # ai_consultation 側の emit_event
        self.tool_events = tool_events  # ai_tools 側の emit_event
        self.answer = answer
        self.count = count


@pytest.fixture()
def run_tools(monkeypatch):
    """responder(call_no, tools, messages) で応答を脚本化して実行する。

    通常ラウンド（1〜10回目）は responder が指定しない限り
    構造化 web_search を返し続ける前提で、各テストは最終
    フェーズ（11回目以降）の応答だけを脚本化する。
    """
    import app.core.ai_consultation as mod
    import app.core.ai_tools as ai_tools

    FakeDDGS.calls = []
    monkeypatch.setattr(ai_tools, "DDGS", FakeDDGS)
    monkeypatch.setattr(
        mod, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))

    events = []
    monkeypatch.setattr(
        mod, "emit_event",
        lambda name, **kw: events.append((name, kw)))
    tool_events = []
    monkeypatch.setattr(
        ai_tools, "emit_event",
        lambda name, **kw: tool_events.append((name, kw)))

    def _run(final_responder):
        calls = []

        def fake_timed(connection, messages, stats, tools=None,
                       timeout=None, is_cancelled=None):
            calls.append({"tools": tools, "messages": list(messages)})
            n = len(calls)
            if n <= 10:
                return _tool_payload(
                    "web_search", {"query": QUERY},
                    call_id=f"call_{n}"), 0.1
            return final_responder(n, tools, list(messages)), 0.1

        monkeypatch.setattr(mod, "_timed_post_chat", fake_timed)
        connection = {
            "endpoint": "https://ai.example.test/v1",
            "api_key": "test-only-key-406",
            "model": "fake-model-1",
            "timeout_seconds": 600,
        }
        messages = [
            {"role": "system", "content": "指示"},
            {"role": "user", "content": "文脈"},
        ]
        answer, count = mod._run_with_tools(
            connection, messages, 406, 1000.0, [0], mod._new_stats())
        return Run(calls, events, tool_events, answer, count)

    return _run


def _calculate_events(run):
    return [kw for name, kw in run.tool_events
            if name == "ai_tool.calculate"]


def _final_retry_events(run):
    return [kw for name, kw in run.events
            if name == "ai_consultation.final_retry"]


def _tool_result_contents(messages):
    return [m.get("content") for m in messages
            if isinstance(m, dict) and m.get("role") == "tool"]


def _assert_retry_request(call):
    """再送リクエストは calculate のみで、明示指示が末尾に
    あること。"""
    assert _tool_names(call["tools"]) == ["calculate"], (
        f"再送のツール定義は calculate のみのはずです: "
        f"{_tool_names(call['tools'])}")
    last = call["messages"][-1]
    text = last.get("content") or ""
    assert "calculate" in text and (
        "だけ" in text or "以外" in text
        or "使え" in text or "使わ" in text), (
        f"再送指示に「calculate 以外のツールは使えない」趣旨が"
        f"ありません: {text!r}")
    assert "文章" in text or "テキスト" in text, (
        f"再送指示に「文章で回答する」趣旨がありません: {text!r}")
    assert "不足" in text, (
        f"再送指示に「不足する場合はその旨を述べる」趣旨が"
        f"ありません: {text!r}")


# ------------------------------------------------------------ 1. tools

def test_final_generation_offers_only_calculate_tool(run_tools):
    """10ラウンド到達後の最終生成の tools は calculate のみで、
    通常ラウンドは従来どおり全ツールが渡る。"""
    run = run_tools(lambda n, tools, messages: _answer_payload())
    assert run.answer == FINAL_ANSWER
    assert run.count == 10
    assert len(run.calls) == 11, len(run.calls)
    for call in run.calls[:10]:
        assert set(_tool_names(call["tools"])) == ALL_TOOL_NAMES, (
            f"通常ラウンドのツール定義が変わっています: "
            f"{_tool_names(call['tools'])}")
    final_tools = run.calls[10]["tools"]
    assert _tool_names(final_tools) == ["calculate"], (
        f"最終生成の tools は calculate のみのはずです: "
        f"{_tool_names(final_tools)}")
    func = final_tools[0].get("function") or {}
    props = (func.get("parameters") or {}).get("properties") or {}
    assert "expression" in props, func


# ------------------------------------------------- 2. structured calculate

def test_final_calculate_is_executed_and_answer_succeeds(run_tools):
    """最終生成の構造化 calculate が実行され、結果がモデルへ
    返り、続く文章回答で成功確定する。"""
    def final(n, tools, messages):
        if n == 11:
            return _tool_payload(
                "calculate", {"expression": FINAL_EXPRESSION},
                call_id="call_final_calc")
        return _answer_payload()

    run = run_tools(final)
    assert run.answer == FINAL_ANSWER
    assert len(run.calls) == 12, len(run.calls)
    # 最終フェーズの続きでも calculate のみが渡る
    assert _tool_names(run.calls[10]["tools"]) == ["calculate"]
    assert _tool_names(run.calls[11]["tools"]) == ["calculate"], (
        f"calculate 実行後の生成でも tools は calculate のみの"
        f"はずです: {_tool_names(run.calls[11]['tools'])}")
    # 計算結果がツール結果としてモデルへ返っている
    results = _tool_result_contents(run.calls[11]["messages"])
    assert any("42" in str(r) for r in results), (
        f"calculate の結果（42）がモデルへ返っていません: {results}")
    # 実行回数とログに数えられる
    assert run.count == 11, run.count
    calc_events = _calculate_events(run)
    assert any(e.get("expression") == FINAL_EXPRESSION
               and e.get("success") for e in calc_events), (
        f"最終フェーズの calculate が ai_tool.calculate に"
        f"記録されていません: {calc_events}")
    assert _final_retry_events(run) == []


# ------------------------------------------------------------ 3. limit

def test_final_calculate_limit_moves_to_tool_less_generation(run_tools):
    """最終フェーズで calculate を返し続けても、上限到達後は
    ツールなし確定生成へ移って終了する（無限往復しない）。

    上限の具体値（目安10回）は固定せず、目安の2倍以内に
    ツールなし生成へ移ることだけを定義する。
    """
    final_calls = {"n": 0}

    def final(n, tools, messages):
        if tools:
            final_calls["n"] += 1
            # 上限が無い実装でもテストが無限に回らないための安全弁。
            # ここへ到達したら下の上限アサーションで失敗する。
            if final_calls["n"] > 100:
                return _answer_payload(DETERMINED_ANSWER)
            return _tool_payload(
                "calculate", {"expression": "1+1"},
                call_id=f"call_final_{n}")
        return _answer_payload(DETERMINED_ANSWER)

    run = run_tools(final)
    assert run.answer == DETERMINED_ANSWER
    final_executions = run.count - 10
    assert final_executions >= 1, (
        f"最終フェーズで calculate が実行されていません: "
        f"count={run.count}")
    assert final_executions <= 20, (
        f"最終フェーズの calculate 往復に上限がありません"
        f"（目安10回の2倍以内に止まるはずです）: "
        f"{final_executions}回")
    # 最後の生成はツールなしで、それ以前の最終フェーズは
    # calculate のみ
    assert not run.calls[-1]["tools"], (
        f"上限到達後の確定生成はツールなしのはずです: "
        f"{_tool_names(run.calls[-1]['tools'])}")
    for call in run.calls[10:-1]:
        assert _tool_names(call["tools"]) == ["calculate"], (
            f"最終フェーズの tools は calculate のみのはずです: "
            f"{_tool_names(call['tools'])}")
    assert _final_retry_events(run) == []


# ------------------------------------------- 4. non-calculate -> retry

def test_final_structured_non_calculate_retries_without_executing(
        run_tools):
    """最終生成の構造化 web_search は実行されず、calculate
    のみ・明示指示付きの再送へ進み、再送の文章で成功確定
    する。"""
    def final(n, tools, messages):
        if n == 11:
            return _tool_payload(
                "web_search", {"query": QUERY},
                call_id="call_final_search")
        return _answer_payload(RETRY_ANSWER)

    run = run_tools(final)
    assert run.answer == RETRY_ANSWER
    assert len(run.calls) == 12, len(run.calls)
    assert _tool_names(run.calls[10]["tools"]) == ["calculate"]
    # 最終生成の web_search は実行されない（実行は通常10回まで）
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    assert run.count == 10, run.count
    _assert_retry_request(run.calls[11])
    retry_events = _final_retry_events(run)
    assert len(retry_events) == 1 and retry_events[0].get("succeeded"), (
        f"再送の成功が記録されていません: {retry_events}")


# ------------------------------------------- 7. text-form (healing) path

def test_final_text_calculate_is_executed_and_answer_succeeds(run_tools):
    """テキスト形式の calculate も最終フェーズで実行され、
    構造化経路と一致する（再送には進まない）。"""
    def final(n, tools, messages):
        if n == 11:
            return _answer_payload(_text_call(
                "calculate", {"expression": FINAL_EXPRESSION}))
        return _answer_payload()

    run = run_tools(final)
    assert run.answer == FINAL_ANSWER
    assert len(run.calls) == 12, len(run.calls)
    assert _tool_names(run.calls[11]["tools"]) == ["calculate"], (
        f"テキスト形式 calculate の実行後の生成でも tools は "
        f"calculate のみのはずです: "
        f"{_tool_names(run.calls[11]['tools'])}")
    results = _tool_result_contents(run.calls[11]["messages"])
    assert any("42" in str(r) for r in results), (
        f"calculate の結果（42）がモデルへ返っていません: {results}")
    assert run.count == 11, run.count
    assert any(e.get("expression") == FINAL_EXPRESSION
               and e.get("success") for e in _calculate_events(run))
    assert _final_retry_events(run) == []


def test_final_text_non_calculate_retries_without_executing(run_tools):
    """テキスト形式の web_search は最終フェーズでも実行されず、
    構造化経路と一致して再送へ進む（現行でも成立する回帰
    ガード）。"""
    def final(n, tools, messages):
        if n == 11:
            return _answer_payload(
                _text_call("web_search", {"query": QUERY}))
        return _answer_payload(RETRY_ANSWER)

    run = run_tools(final)
    assert run.answer == RETRY_ANSWER
    assert len(run.calls) == 12, len(run.calls)
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    assert run.count == 10, run.count
    _assert_retry_request(run.calls[11])
