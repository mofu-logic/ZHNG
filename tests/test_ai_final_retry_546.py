"""Issue #546: AI相談の最終再送で calculate を使えるようにし、
空の応答と前置きだけの応答を再送で救済する。

仕様（Issue #546、本テストで固定する契約）:

1. 最終再送でも ``calculate`` だけ使える（回数上限つき）。
   調査系ツール（web_search／web_fetch 等）は再送でも使えず、
   渡されるツール定義は calculate のみで、調査系の呼び出しは
   実行されず失敗確定する。再送の calculate（構造化／テキスト
   形式）は実行され、結果がモデルへ返り、実行回数に数えられる。
   再送の calculate 往復には上限があり、上限到達後はツールなし
   の確定生成へ移って文章回答を書かせる。その確定生成でツール
   呼び出し・空の応答・前置きだけの応答が返れば、再送へ戻らず
   失敗確定する（無限往復しない）。
   上限の具体値は実装判断とし、本テストでは仮置きとして
   「少なくとも3回は使え、10回以内にツールなし生成へ移る」
   ことだけを定義する（最終フェーズの上限10回を超えない想定。
   依存関係のある計算を順に行うには1回では足りないため下限も
   置く）。最終フェーズ（calculate のみ）との統合の形自体は
   固定しない。
2. 空の応答（本文もツール呼び出しも無い。content が None／
   空文字／空白のみ、思考（reasoning_content）だけの場合を
   含む）が通常フェーズで返ったら、即失敗にせず最終再送へ
   進む（ワイス相談137の実例）。再送でも空なら、さらなる
   再送はせず失敗確定する。再送の calculate の後に空が返った
   場合も同様に失敗確定する。
3. 前置きだけの短い本文（ミラー相談139: 69字の宣言文だけ）は
   回答として受け取らず、続きを書かせる再送へ進む。再送では
   前置きが文脈に含まれ、続きを最後まで書くよう指示され、
   最終回答は前置きと続きの両方を含む。再送でも前置きだけ
   なら失敗確定する。
   前置き判定の物差しは実装判断とし、本テストでは仮置きと
   して「短く（目安100字以下）、これから分析・確認・まとめを
   行う旨の宣言だけで、結論・判断・数値・見出しを含まない
   本文」を前置きの例とし、逆に結論・判断・判断不能と理由を
   含む短い回答（見出し付き・数十文字・一文だけのものを含む）
   は通常の回答として再送なしで受け取ることを定義する。
   文字数だけで弾く判定は、短い正常回答のガードで落とす。
4. 再送の指示文は、calculate 以外のツールは使えないこと、
   集まった情報で文章の回答を書くこと、情報が不足する場合は
   その旨と不足している情報を述べることを伝える（従来の
   「ツールはもう使えません」から更新する）。前置きの再送では
   続きを最後まで書く趣旨も伝える。
5. ログは従来どおり ``ai_consultation.final_retry`` に再送の
   実施と成否を1件記録する（空・前置きを契機とする再送も
   含む。回答本文は含めない）。

範囲の仮置き: 対象はツール有効時の実行ループ
（``_run_with_tools``）とする。ツールOFF時の単発生成、最終
フェーズ・確定フェーズ（再送の上限到達後を除く）で空・
前置きが返った場合の扱いは本テストでは定義しない。

フェイク境界（契約）: ``_run_with_tools`` を直接呼び、API
呼び出し（``_timed_post_chat``）と時刻をフェイクに差し替える
（test_ai_final_calculate_406.py の流儀）。ツール実行は実物の
``execute_tool`` を通し、web_search の実装置（``DDGS``）だけを
フェイクにして実ネットワークを避ける。calculate は実物の
評価器で計算する。DB は使わない。

Red の確認（想定）: 現行コードは再送をツールなし1回で行い、
空の応答は通常フェーズで即失敗し、前置きだけの本文は回答
として受け取るため、再送の calculate 実行・上限後のツール
なし生成・空と前置きの再送の各テストが振る舞いの不一致で
失敗する想定。短い正常回答のガードは現行でも成立する
回帰ガードである。既存の再送テスト（#399／#406）のうち
「再送ではツール定義を渡さない」という旧仕様の断言は、本
Issue の仕様変更に合わせて calculate のみを渡す断言へ更新
する。
"""

import json
import types

import pytest

QUERY = "1301 極洋 減価償却費 30億円"
FINAL_ANSWER = "## 結論\n\n計算結果は42です。\n"
RETRY_ANSWER = "## 結論（再送）\n\n集まった情報の範囲で回答します。\n"
DETERMINED_ANSWER = "## 結論（確定生成）\n\nツールなしで回答します。\n"
CONTINUATION = (
    "## 結論\n\n監視です。配当利回りは4.2%ですが、"
    "減配リスクが高いため、現時点では買い増しません。\n"
)
EXPRESSION = "6*7"

# ミラー相談139（69字の宣言文だけ）に寄せた前置きの例（69字）。
PRELUDE_69 = (
    "承知しました。これから対象銘柄について、配当の"
    "持続可能性、財務の安全性、株価の割安感を順に丁寧に確認し、"
    "最後に投資判断をまとめていきます。"
)
PRELUDE_VARIANT = (
    "分析を開始します。まず配当履歴と業績推移を確認し、"
    "そのうえで結論を述べます。"
)
PRELUDE_SHORT = "これから分析します。"

SHORT_COMPLETE_ANSWERS = [
    # 結論と数値・理由を含む短い回答
    "結論は保有継続です。配当利回り4.2%に対し減配リスクは低く、"
    "現時点では売る理由がありません。",
    # 判断不能と不足理由を含む短い回答
    "判断不能です。配当方針に関する開示が不足しており、"
    "手元の情報では結論を出せません。",
    # 判断を含む一文だけの回答
    "監視と判断します。配当利回りは4.2%ですが、"
    "減配リスクが高いためです。",
    # 見出し付きの短い回答（宣言風の文末でも結論がある）
    "## 結論\n\n監視です。利回りは魅力的ですが、"
    "利益の持続性に懸念があります。",
    # 一文だけの結論
    "保有継続です。",
    # 判断を含む一文で、文末が宣言文の形（見ていきます／
    # 述べます／まとめます）でも前置きとしない（レビュー要対応）
    "買い増しを見送り、様子を見ていきます。",
    "監視が妥当であることを述べます。",
    "保有継続が妥当だとまとめます。",
    "保有を継続し、配当の推移を見ていきます。",
    "現時点では購入を控え、配当の推移を見ていきます。",
    "売却せず保有を続け、業績の推移を見ていきます。",
    "財務は健全であり、保有継続が望ましいと述べます。",
    "株価は割高だとまとめます。",
]


# ------------------------------------------------------------ payloads

def _answer_payload(text=FINAL_ANSWER):
    return {"choices": [{"message": {"role": "assistant",
                                     "content": text}}]}


def _empty_payload(kind):
    message = {"role": "assistant", "content": None}
    if kind == "empty_string":
        message["content"] = ""
    elif kind == "whitespace":
        message["content"] = "  \n\t "
    elif kind == "reasoning_only":
        message["reasoning_content"] = "思考だけが返り本文が無い"
    elif kind != "none":
        raise AssertionError(f"未知の空応答の種類です: {kind}")
    return {"choices": [{"message": message}]}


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


def _sequence(*payloads):
    """応答を順に返し、尽きたら通常の文章回答を返す。

    余分な呼び出しが起きた場合は文章回答で成功してしまうため、
    呼び出し回数の断言で「余分な再送」を検出できる。
    """
    state = {"index": 0}

    def responder(n, tools, messages):
        index = state["index"]
        state["index"] += 1
        if index < len(payloads):
            return payloads[index]
        return _answer_payload()

    return responder


def _normal_rounds_then(*payloads):
    """通常10ラウンドは web_search、以降は payloads を順に返す。"""
    tail = _sequence(*payloads)

    def responder(n, tools, messages):
        if n <= 10:
            return _tool_payload(
                "web_search", {"query": QUERY}, call_id=f"call_{n}")
        return tail(n, tools, messages)

    return responder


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
    def __init__(self, answer, count):
        self.answer = answer
        self.count = count


class Harness:
    """responder(call_no, tools, messages) で応答を脚本化する。

    失敗した場合も calls／events を保持するので、再送の回数や
    ログを失敗後にも検証できる。
    """

    def __init__(self, monkeypatch):
        import app.core.ai_consultation as mod
        import app.core.ai_tools as ai_tools

        self.mod = mod
        self.monkeypatch = monkeypatch
        self.calls = []       # [{tools, messages}, ...]
        self.events = []      # ai_consultation 側の emit_event
        self.tool_events = []  # ai_tools 側の emit_event
        FakeDDGS.calls = []
        monkeypatch.setattr(ai_tools, "DDGS", FakeDDGS)
        monkeypatch.setattr(
            mod, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
        monkeypatch.setattr(
            mod, "emit_event",
            lambda name, **kw: self.events.append((name, kw)))
        monkeypatch.setattr(
            ai_tools, "emit_event",
            lambda name, **kw: self.tool_events.append((name, kw)))

    def run(self, responder):
        def fake_timed(connection, messages, stats, tools=None,
                       timeout=None, is_cancelled=None):
            self.calls.append(
                {"tools": tools, "messages": list(messages)})
            return responder(
                len(self.calls), tools, list(messages)), 0.1

        self.monkeypatch.setattr(
            self.mod, "_timed_post_chat", fake_timed)
        connection = {
            "endpoint": "https://ai.example.test/v1",
            "api_key": "test-only-key-546",
            "model": "fake-model-1",
            "timeout_seconds": 600,
        }
        messages = [
            {"role": "system", "content": "指示"},
            {"role": "user", "content": "文脈"},
        ]
        answer, count = self.mod._run_with_tools(
            connection, messages, 546, 1000.0, [0],
            self.mod._new_stats())
        return Run(answer, count)

    def final_retry_events(self):
        return [kw for name, kw in self.events
                if name == "ai_consultation.final_retry"]


@pytest.fixture()
def harness(monkeypatch):
    return Harness(monkeypatch)


# ------------------------------------------------------------ helpers

def _tool_result_contents(messages):
    return [m.get("content") for m in messages
            if isinstance(m, dict) and m.get("role") == "tool"]


def _instruction_text(call):
    """再送リクエスト末尾の指示文（最後の user メッセージ）。"""
    for message in reversed(call["messages"]):
        if isinstance(message, dict) and message.get("role") == "user":
            return message.get("content") or ""
    return ""


def _assert_retry_call(call):
    """再送リクエストは calculate のみを渡し、制限と文章回答と
    不足明示の指示を含むこと。"""
    assert _tool_names(call["tools"]) == ["calculate"], (
        f"再送の tools は calculate のみのはずです: "
        f"{_tool_names(call['tools'])}")
    text = _instruction_text(call)
    assert "calculate" in text, (
        f"再送指示に calculate のみ使える趣旨がありません: {text!r}")
    assert ("だけ" in text or "以外" in text
            or "使え" in text or "使わ" in text), (
        f"再送指示に調査系ツールは使えない趣旨がありません: {text!r}")
    assert "文章" in text or "回答" in text, (
        f"再送指示に文章で回答する趣旨がありません: {text!r}")
    assert "不足" in text, (
        f"再送指示に不足する場合はその旨を述べる趣旨が"
        f"ありません: {text!r}")


def _assert_final_retry_log(harness, succeeded):
    events = harness.final_retry_events()
    assert len(events) == 1, (
        f"再送ログ ai_consultation.final_retry が1件あるはずです: "
        f"{events}")
    assert bool(events[0].get("succeeded")) is succeeded, events
    # 回答本文はログに含めない
    dump = json.dumps(events[0], ensure_ascii=False, default=str)
    assert RETRY_ANSWER not in dump
    assert CONTINUATION not in dump


def _retry_limit_responder(tool_less_payload):
    """通常10回→最終フェーズで web_search（再送契機）→再送では
    tools がある限り calculate を返し続け、ツールなし生成で
    tool_less_payload を返す。

    上限が無い実装でもテストが無限に回らないよう、再送の
    calculate が30回を超えたら文章回答を返す安全弁を置く
    （その場合は上限の断言で失敗する）。
    """
    state = {"retry_calculate": 0}

    def responder(n, tools, messages):
        if n <= 10:
            return _tool_payload(
                "web_search", {"query": QUERY}, call_id=f"call_{n}")
        if n == 11:
            return _tool_payload(
                "web_search", {"query": QUERY},
                call_id="call_final_search")
        if tools:
            state["retry_calculate"] += 1
            if state["retry_calculate"] > 30:
                return _answer_payload(DETERMINED_ANSWER)
            return _tool_payload(
                "calculate", {"expression": "1+1"},
                call_id=f"call_retry_{n}")
        return tool_less_payload

    return responder


def _assert_retry_calculate_limit(harness, run_count):
    """再送の calculate 実行が仮置きの範囲（3〜10回）に収まり、
    最後の生成がツールなしであることを検証し、実行回数を返す。"""
    executions = run_count - 10
    assert executions >= 3, (
        f"再送で calculate が少なくとも3回使えるはずです: "
        f"count={run_count}")
    assert executions <= 10, (
        f"再送の calculate 往復に上限がありません"
        f"（10回以内にツールなし生成へ移るはずです）: "
        f"{executions}回")
    assert not harness.calls[-1]["tools"], (
        f"上限到達後の確定生成はツールなしのはずです: "
        f"{_tool_names(harness.calls[-1]['tools'])}")
    for call in harness.calls[11:-1]:
        assert _tool_names(call["tools"]) == ["calculate"], (
            f"再送の tools は calculate のみのはずです: "
            f"{_tool_names(call['tools'])}")
    return executions


# ------------------------------------------- 1. calculate in final retry

def test_final_retry_offers_only_calculate_and_executes_it(harness):
    """最終フェーズの調査系呼び出しで再送へ進み、再送では
    calculate のみが渡って実行され、続く文章回答で成功する。"""
    run = harness.run(_normal_rounds_then(
        _tool_payload("web_search", {"query": QUERY},
                      call_id="call_final_search"),
        _tool_payload("calculate", {"expression": EXPRESSION},
                      call_id="call_retry_calc"),
        _answer_payload(RETRY_ANSWER),
    ))
    assert run.answer == RETRY_ANSWER
    assert len(harness.calls) == 13, len(harness.calls)
    _assert_retry_call(harness.calls[11])
    assert _tool_names(harness.calls[12]["tools"]) == ["calculate"], (
        f"calculate 実行後の再送でも tools は calculate のみの"
        f"はずです: {_tool_names(harness.calls[12]['tools'])}")
    results = _tool_result_contents(harness.calls[12]["messages"])
    assert any("42" in str(r) for r in results), (
        f"calculate の結果（42）がモデルへ返っていません: {results}")
    # 最終フェーズの web_search は実行されず、再送の calculate
    # だけが通常10回に加算される
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    assert run.count == 11, run.count
    _assert_final_retry_log(harness, succeeded=True)


def test_final_retry_text_calculate_is_executed(harness):
    """テキスト形式の calculate も再送で実行され、構造化経路と
    一致する。"""
    run = harness.run(_normal_rounds_then(
        _tool_payload("web_search", {"query": QUERY},
                      call_id="call_final_search"),
        _answer_payload(_text_call(
            "calculate", {"expression": EXPRESSION})),
        _answer_payload(RETRY_ANSWER),
    ))
    assert run.answer == RETRY_ANSWER
    assert len(harness.calls) == 13, len(harness.calls)
    _assert_retry_call(harness.calls[11])
    results = _tool_result_contents(harness.calls[12]["messages"])
    assert any("42" in str(r) for r in results), (
        f"calculate の結果（42）がモデルへ返っていません: {results}")
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    assert run.count == 11, run.count
    _assert_final_retry_log(harness, succeeded=True)


def test_final_retry_research_tool_is_not_executed_and_fails(harness):
    """再送で調査系ツールが返ったら実行されず失敗確定する
    （さらなる再送はしない）。"""
    with pytest.raises(RuntimeError):
        harness.run(_normal_rounds_then(
            _tool_payload("web_search", {"query": QUERY},
                          call_id="call_final_search"),
            _tool_payload("web_search", {"query": QUERY},
                          call_id="call_retry_search"),
        ))
    assert len(harness.calls) == 12, len(harness.calls)
    _assert_retry_call(harness.calls[11])
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    _assert_final_retry_log(harness, succeeded=False)


@pytest.mark.parametrize("trigger,kind", [
    ("empty", "structured"),
    ("prelude", "text"),
    ("empty", "simultaneous"),
])
def test_retry_research_tool_error_reason_names_final_retry(
        harness, trigger, kind):
    """通常フェーズの空・前置き契機の再送で調査系ツール
    （構造化／テキスト形式／calculate との同時返却）が返ったら、
    どれも実行されず失敗し、理由文は最終再送で calculate 以外を
    返したことが分かる形になる（上限到達に触れない）。"""
    trigger_payload = (
        _empty_payload("none") if trigger == "empty"
        else _answer_payload(PRELUDE_69))
    if kind == "structured":
        retry_payload = _tool_payload(
            "web_search", {"query": QUERY}, call_id="call_retry_search")
    elif kind == "text":
        retry_payload = _answer_payload(
            _text_call("web_search", {"query": QUERY}))
    else:
        retry_payload = {"choices": [{"message": {
            "role": "assistant", "content": None,
            "tool_calls": [
                {"id": "call_retry_calc", "type": "function",
                 "function": {"name": "calculate",
                              "arguments": json.dumps(
                                  {"expression": EXPRESSION})}},
                {"id": "call_retry_search", "type": "function",
                 "function": {"name": "web_search",
                              "arguments": json.dumps(
                                  {"query": QUERY})}},
            ],
        }}]}
    with pytest.raises(RuntimeError) as excinfo:
        harness.run(_sequence(trigger_payload, retry_payload))
    assert "最終再送でcalculate以外のツール呼び出し" in (
        str(excinfo.value)), excinfo.value
    assert "上限到達" not in str(excinfo.value), excinfo.value
    assert len(harness.calls) == 2, len(harness.calls)
    assert FakeDDGS.calls == [], FakeDDGS.calls
    calc_events = [kw for name, kw in harness.tool_events
                   if name == "ai_tool.calculate"]
    assert calc_events == [], calc_events
    _assert_final_retry_log(harness, succeeded=False)


def test_final_retry_calculate_limit_moves_to_tool_less_answer(
        harness):
    """再送で calculate を返し続けても、上限到達後はツールなし
    確定生成へ移って文章回答を書かせる。"""
    run = harness.run(_retry_limit_responder(
        _answer_payload(DETERMINED_ANSWER)))
    assert run.answer == DETERMINED_ANSWER
    executions = _assert_retry_calculate_limit(harness, run.count)
    assert len(harness.calls) == 11 + executions + 1, (
        len(harness.calls), executions)
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    _assert_final_retry_log(harness, succeeded=True)


def test_final_retry_calculate_limit_tool_less_tool_call_fails(
        harness):
    """上限後のツールなし確定生成でツール呼び出しが返ったら、
    実行されず、再送へ戻らず失敗確定する。"""
    with pytest.raises(RuntimeError) as excinfo:
        harness.run(_retry_limit_responder(
            _tool_payload("calculate", {"expression": EXPRESSION},
                          call_id="call_determined_calc")))
    # 理由文は再送内の確定生成であることが分かる形にし、
    # 通常フェーズの上限到達を理由にしない（レビュー要対応）
    assert "最終再送の確定生成でツール呼び出し" in str(excinfo.value), (
        excinfo.value)
    assert "上限到達" not in str(excinfo.value), excinfo.value
    # 実行回数は harness 経由では数えられないため、呼び出し列の
    # 形（再送の calculate の後にツールなし生成が1回だけ）で
    # 上限と無限往復しないことを検証する
    retry_calls = harness.calls[11:]
    assert len(retry_calls) >= 4, (
        f"再送で calculate が少なくとも3回使えるはずです: "
        f"{len(retry_calls)}")
    assert len(retry_calls) <= 11, (
        f"再送の calculate 往復に上限がありません: "
        f"{len(retry_calls)}")
    assert not retry_calls[-1]["tools"], (
        f"上限到達後の確定生成はツールなしのはずです: "
        f"{_tool_names(retry_calls[-1]['tools'])}")
    for call in retry_calls[:-1]:
        assert _tool_names(call["tools"]) == ["calculate"]
    # ツールなし確定生成の calculate（6*7）は実行されない
    calc_events = [kw for name, kw in harness.tool_events
                   if name == "ai_tool.calculate"]
    assert not any(e.get("expression") == EXPRESSION
                   for e in calc_events), calc_events
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    _assert_final_retry_log(harness, succeeded=False)


@pytest.mark.parametrize("kind", ["empty", "prelude"])
def test_tool_less_generation_after_retry_limit_incomplete_fails(
        harness, kind):
    """上限後のツールなし確定生成で空・前置きだけが返ったら、
    回答として受け取らず失敗確定する。"""
    payload = (
        _empty_payload("none") if kind == "empty"
        else _answer_payload(PRELUDE_69))
    with pytest.raises(RuntimeError):
        harness.run(_retry_limit_responder(payload))
    retry_calls = harness.calls[11:]
    assert 4 <= len(retry_calls) <= 11, (
        f"再送の calculate 上限の範囲外です: {len(retry_calls)}")
    assert not retry_calls[-1]["tools"]
    _assert_final_retry_log(harness, succeeded=False)


@pytest.mark.parametrize("kind", ["empty", "prelude"])
def test_retry_incomplete_after_calculate_fails(harness, kind):
    """再送の calculate の後に空・前置きだけが返ったら、回答と
    して受け取らず失敗確定する。"""
    payload = (
        _empty_payload("none") if kind == "empty"
        else _answer_payload(PRELUDE_69))
    with pytest.raises(RuntimeError):
        harness.run(_normal_rounds_then(
            _tool_payload("web_search", {"query": QUERY},
                          call_id="call_final_search"),
            _tool_payload("calculate", {"expression": EXPRESSION},
                          call_id="call_retry_calc"),
            payload,
        ))
    assert len(harness.calls) == 13, len(harness.calls)
    _assert_retry_call(harness.calls[11])
    _assert_final_retry_log(harness, succeeded=False)


# ------------------------------------------------------------ 2. empty

@pytest.mark.parametrize(
    "kind", ["none", "empty_string", "whitespace", "reasoning_only"])
def test_empty_normal_response_goes_to_final_retry(harness, kind):
    """通常フェーズの空の応答は即失敗にせず最終再送へ進み、
    再送の文章回答で成功確定する。"""
    run = harness.run(_sequence(
        _empty_payload(kind),
        _answer_payload(RETRY_ANSWER),
    ))
    assert run.answer == RETRY_ANSWER
    assert len(harness.calls) == 2, len(harness.calls)
    _assert_retry_call(harness.calls[1])
    assert run.count == 0, run.count
    _assert_final_retry_log(harness, succeeded=True)


def test_empty_after_tool_rounds_retry_can_calculate(harness):
    """ツール往復の途中で空が返っても、それまでの文脈を引き継いだ
    再送へ進み、再送で calculate が使える。"""
    run = harness.run(_sequence(
        _tool_payload("web_search", {"query": QUERY},
                      call_id="call_1"),
        _tool_payload("web_search", {"query": QUERY},
                      call_id="call_2"),
        _empty_payload("none"),
        _tool_payload("calculate", {"expression": EXPRESSION},
                      call_id="call_retry_calc"),
        _answer_payload(RETRY_ANSWER),
    ))
    assert run.answer == RETRY_ANSWER
    assert len(harness.calls) == 5, len(harness.calls)
    _assert_retry_call(harness.calls[3])
    # それまでのツール結果が再送の文脈に残っている
    results = _tool_result_contents(harness.calls[3]["messages"])
    assert len(results) == 2, results
    results = _tool_result_contents(harness.calls[4]["messages"])
    assert any("42" in str(r) for r in results), (
        f"calculate の結果（42）がモデルへ返っていません: {results}")
    assert len(FakeDDGS.calls) == 2, FakeDDGS.calls
    assert run.count == 3, run.count
    _assert_final_retry_log(harness, succeeded=True)


def test_empty_retry_response_fails_without_further_retry(harness):
    """再送でも空なら、さらなる再送はせず失敗確定する。"""
    with pytest.raises(RuntimeError):
        harness.run(_sequence(
            _empty_payload("none"),
            _empty_payload("reasoning_only"),
        ))
    assert len(harness.calls) == 2, len(harness.calls)
    _assert_retry_call(harness.calls[1])
    _assert_final_retry_log(harness, succeeded=False)


# ------------------------------------------------------------ 3. prelude

@pytest.mark.parametrize(
    "prelude", [PRELUDE_69, PRELUDE_VARIANT, PRELUDE_SHORT])
def test_prelude_only_normal_response_goes_to_continuation_retry(
        harness, prelude):
    """前置きだけの本文は回答として受け取らず、前置きを文脈に
    含めた続きの再送へ進み、最終回答は両方を含む。"""
    run = harness.run(_sequence(
        _answer_payload(prelude),
        _answer_payload(CONTINUATION),
    ))
    assert len(harness.calls) == 2, len(harness.calls)
    _assert_retry_call(harness.calls[1])
    retry_messages = harness.calls[1]["messages"]
    assert any(
        isinstance(m, dict) and prelude in str(m.get("content") or "")
        for m in retry_messages), (
        f"再送の文脈に前置きが含まれていません: {retry_messages}")
    instruction = _instruction_text(harness.calls[1])
    assert "続き" in instruction or "最後まで" in instruction, (
        f"再送指示に続きを最後まで書く趣旨がありません: "
        f"{instruction!r}")
    assert run.answer.startswith(prelude), run.answer
    assert CONTINUATION.strip() in run.answer, run.answer
    assert run.count == 0, run.count
    _assert_final_retry_log(harness, succeeded=True)


def test_prelude_after_tool_rounds_retry_can_calculate(harness):
    """ツール往復の後に前置きだけが返っても再送へ進み、再送で
    calculate が使え、最終回答は前置きと続きの両方を含む。"""
    run = harness.run(_sequence(
        _tool_payload("web_search", {"query": QUERY},
                      call_id="call_1"),
        _answer_payload(PRELUDE_VARIANT),
        _tool_payload("calculate", {"expression": EXPRESSION},
                      call_id="call_retry_calc"),
        _answer_payload(CONTINUATION),
    ))
    assert len(harness.calls) == 4, len(harness.calls)
    _assert_retry_call(harness.calls[2])
    results = _tool_result_contents(harness.calls[3]["messages"])
    assert any("42" in str(r) for r in results), (
        f"calculate の結果（42）がモデルへ返っていません: {results}")
    assert run.answer.startswith(PRELUDE_VARIANT), run.answer
    assert CONTINUATION.strip() in run.answer, run.answer
    assert len(FakeDDGS.calls) == 1, FakeDDGS.calls
    assert run.count == 2, run.count
    _assert_final_retry_log(harness, succeeded=True)


def test_prelude_retry_response_fails_without_further_retry(harness):
    """再送でも前置きだけなら、さらなる再送はせず失敗確定する。"""
    with pytest.raises(RuntimeError):
        harness.run(_sequence(
            _answer_payload(PRELUDE_69),
            _answer_payload(PRELUDE_VARIANT),
        ))
    assert len(harness.calls) == 2, len(harness.calls)
    _assert_retry_call(harness.calls[1])
    _assert_final_retry_log(harness, succeeded=False)


@pytest.mark.parametrize("answer", SHORT_COMPLETE_ANSWERS)
def test_short_complete_answer_is_accepted_without_retry(
        harness, answer):
    """結論・判断を含む短い回答は、前置きと誤判定されず再送
    なしで受け取る（回帰ガード）。"""
    run = harness.run(_sequence(_answer_payload(answer)))
    assert run.answer == answer
    assert len(harness.calls) == 1, len(harness.calls)
    assert harness.final_retry_events() == []
