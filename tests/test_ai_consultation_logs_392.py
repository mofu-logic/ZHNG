"""Issue #392: AI相談の解析用ログ（ラウンド記録・ヒーリング区別・結果サイズ等）。

仕様（Issue #392 本文。本テストで固定する命名契約）:
ログ方針に従い、回答本文・送信文脈・ツール結果の内容は記録しない。
記録するのは件数・サイズ・成否などのメタ情報のみとする。

1. ラウンド単位の記録（INFO）: イベント名は
   ``ai_consultation.round`` とする。属性は次のとおり。
   - consultation_id: 相談ID
   - round: ラウンド番号（1始まり）
   - source: 呼び出し元。構造化 tool_calls の場合は "structured"、
     テキスト形式の解釈（ヒーリング）経由の場合は "text_healing"
   - tool_calls_count: そのラウンドで要求されたツール件数
     （最終回答のラウンドは 0）
   - response_chars: 応答本文（content）の文字数。
     構造化ツールコールで content が無い場合は 0
   - elapsed_seconds: そのラウンドの所要時間（秒、0以上）
2. 解釈不能で失敗したときの記録（WARNING）: イベント名は
   ``ai_consultation.unparseable`` とする。属性は consultation_id、
   response_chars（応答の文字数）、format_kind（形式の種別）。
   応答本文は含めない。失敗判定の対象は Issue #387 の確定仕様どおり
   XMLブロック風（format_kind="xml"）のみで、JSON風・その他の
   テキスト形式は対象外（通常の最終回答として成功扱い）とする。
   後者は #392 でも失敗判定の範囲を広げないことの回帰ガードとして
   固定する。
3. 完了・失敗サマリへの追加: 既存の ``ai_consultation.completed`` /
   ``ai_consultation.failed`` に属性 ``rounds``（完了したラウンド数）
   を加える。API が usage を返した場合は ``input_tokens`` /
   ``output_tokens``（全ラウンドの合算）も記録し、返さない場合は
   記録しない。usage の入力キーは OpenAI 形式の prompt_tokens /
   completion_tokens を正とする。
4. ツール実行ログへの追加: 既存の ``ai_tool.web_search`` /
   ``ai_tool.web_fetch`` の成功記録に属性 ``result_chars``
   （モデルへ返した結果文字列の文字数）を加える。

5. 解釈不能になったラウンドの記録（PR #394 レビュー要対応1）:
   API応答が得られたラウンドは、応答の解釈で失敗しても
   ``ai_consultation.round`` に記録し、失敗サマリの ``rounds`` に
   数える（APIエラーで応答が得られなかったラウンドは数えない）。
   解釈不能ラウンドの ``source`` は解釈経由を示す "text_healing"、
   ``tool_calls_count`` は件数不明を表す -1 とする。
   ``ai_consultation.unparseable`` にも ``round`` 属性を付ける。

フェイク境界（契約）: chat completions は httpx を差し替える
（test_ai_tool_call_healing_387.py の ScriptedChat の流儀）。
ツール実装置は ``app.core.ai_tools`` の ``DDGS``／``httpx``／
``getaddrinfo`` を monkeypatch で差し替える。ログは DB の
app_logs を読んで検証する（test_ai_builtin_tools_379.py の流儀）。
実ネットワーク・実時刻には依存しない。

Red の確認（想定）: 現行コードにはラウンド記録・解釈不能記録が
無く、サマリに rounds / トークン使用量が無く、ツール実行ログに
result_chars が無いため、各テストはイベント・属性の不在で
失敗する想定。セットアップ由来のエラー（DB 接続等）では
失敗しないこと。
"""

import ipaddress
import json
import socket
import time

import httpx
import pytest

from conftest import seed_settings, seed_stock_holding

CONSULT_URL = "/api/v1/ai-consultations"
CONN_URL = "/api/v1/ai-connections"
SKILL_URL = "/api/v1/ai-skills"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-logs-key-392"
MODEL = "fake-model-1"
CONN_NAME = "テスト接続"
CODE = "9999"

SKILL_NAME = "consult-skill"
SKILL_BODY_MARKER = "スキル本文マーカー分析手順"
SKILL_MD = (
    "---\n"
    f"name: {SKILL_NAME}\n"
    "description: テスト用スキル\n"
    "---\n"
    "\n"
    f"# 分析手順\n\n{SKILL_BODY_MARKER}に従って分析してください。\n"
)
REQUEST_TEXT = "要望マーカー最新情報を調べてください"
FINAL_ANSWER = "## 結論\n\n**調査完了**です。\n"

QUERY = "1301 極洋 減価償却費 30億円"
# 取得先は対象外ホストにする（irbank.net は Issue #429 で
# web_fetch の拒否対象になったため、成功経路の確認に使えない）
FETCH_URL = "https://allowed.example.test/E00012/financials/csv"
FETCH_HOST = "allowed.example.test"
SEARCH_TITLE = "検索結果タイトルマーカー"
SNIPPET_MARKER = "スニペット本文マーカー"
FETCH_MARKER = "取得本文マーカー株式分析"

SUCCEEDED = {"succeeded", "success", "completed", "done", "complete",
             "ok", "完了", "成功"}
FAILED = {"failed", "failure", "error", "失敗", "エラー"}

TEXT_CALL_SEARCH = (
    "<tool_call>\n"
    "<function=web_search>\n"
    "<parameter=query>\n"
    f"{QUERY}\n"
    "</parameter>\n"
    "</function>\n"
    "</tool_call>"
)

TEXT_CALLS_BOTH = (
    TEXT_CALL_SEARCH + "\n"
    "<tool_call>\n"
    "<function=web_fetch>\n"
    "<parameter=url>\n"
    f"{FETCH_URL}\n"
    "</parameter>\n"
    "</function>\n"
    "</tool_call>"
)

# XMLブロック風だが構造が壊れていて解釈できない応答
BROKEN_XML = (
    "<tool_call>\n<function=web_search>\n<parameter=query>\n"
    "壊れた応答マーカー\n</parameter>\n</function>\n"
)
# JSON風のツールコール（テキスト形式）
JSON_LIKE_CALL = json.dumps(
    {"tool_call": {"name": "web_search",
                   "arguments": {"query": QUERY}}},
    ensure_ascii=False)
# XMLでもJSONでもない形式のツールコール風テキスト
OTHER_LIKE_CALL = f"tool_call: web_search query={QUERY}"


# ------------------------------------------------------------ fake chat API

class _ChatResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self._payload = payload or {}
        self.text = json.dumps(self._payload)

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

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("POST", "https://ai.example.test"),
                response=None,
            )


def _answer_payload(text=FINAL_ANSWER, usage=None):
    payload = {"choices": [{"message": {"role": "assistant",
                                        "content": text}}]}
    if usage is not None:
        payload["usage"] = usage
    return payload


def _tool_payload(name, arguments, call_id="call_1", usage=None):
    payload = {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(arguments)},
        }],
    }}]}
    if usage is not None:
        payload["usage"] = usage
    return payload


def _usage(prompt, completion):
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion}


class ScriptedChat:
    """chat completions の応答をテストごとに差し替えるフェイク。"""

    def __init__(self):
        self.calls = []  # 送信 payload の列
        self.responder = lambda n, payload: _answer_payload()

    def handle(self, url, payload):
        self.calls.append(payload)
        result = self.responder(len(self.calls), payload)
        if isinstance(result, _ChatResponse):
            return result
        return _ChatResponse(200, result)


def _has_tool_result(payload):
    messages = (payload or {}).get("messages") or []
    return any(isinstance(m, dict) and m.get("role") == "tool"
               for m in messages)


def _tool_once_then_answer(name, arguments, answer=FINAL_ANSWER,
                           usages=None):
    """1回目は構造化ツールコール、ツール結果を受けたら散文を返す。

    usages を渡すと (1回目, 2回目) の usage を各応答に載せる。
    """
    def responder(n, payload):
        if _has_tool_result(payload):
            usage = usages[1] if usages else None
            return _answer_payload(answer, usage=usage)
        usage = usages[0] if usages else None
        return _tool_payload(name, arguments, usage=usage)
    return responder


def _text_then_answer(text, answer=FINAL_ANSWER):
    """1回目はテキスト形式を返し、ツール結果を受けたら散文を返す。"""
    def responder(n, payload):
        if _has_tool_result(payload):
            return _answer_payload(answer)
        return _answer_payload(text)
    return responder


# ------------------------------------------------------------ fake web

def _article_html(marker=FETCH_MARKER):
    paras = "".join(
        f"<p>{marker}に関する本文です。"
        "株式の分析では事実の確認が重要であり、決算短信や適時開示を"
        "丁寧に読み解くことで判断の精度が高まります。"
        f"これは段落{i}です。</p>"
        for i in range(3)
    )
    return (
        "<html><head><title>記事タイトル</title></head><body>"
        f"<article><h1>{marker}</h1>{paras}</article>"
        "</body></html>"
    )


class FakeWeb:
    """web_fetch 用 HTTP のフェイク。取得した URL を記録する。"""

    def __init__(self):
        self.calls = []

    def handle(self, method, url):
        self.calls.append(url)
        return httpx.Response(
            200,
            content=_article_html().encode("utf-8"),
            headers={"Content-Type": "text/html; charset=utf-8"},
            request=httpx.Request(method, url),
        )


# ------------------------------------------------------------ fake DDGS

class FakeDDGS:
    """ddgs の DDGS クラスのフェイク（クラス属性でテストが制御）。"""

    results = []
    calls = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def text(self, query, max_results=None, **kwargs):
        FakeDDGS.calls.append(
            {"query": query, "max_results": max_results})
        results = list(FakeDDGS.results)
        if max_results:
            results = results[:max_results]
        return results

    def search(self, query, **kwargs):
        return self.text(query, **kwargs)


def _default_search_results():
    return [
        {
            "title": f"{SEARCH_TITLE}{i}",
            "href": f"https://result.example.test/page{i}",
            "body": f"{SNIPPET_MARKER}{i}の内容です",
        }
        for i in range(1, 4)
    ]


# ------------------------------------------------------------ fake DNS

def _make_fake_getaddrinfo(real_getaddrinfo):
    def fake_getaddrinfo(host, port, family=0, type=0, proto=0,
                         flags=0):
        ip = None
        if isinstance(host, str):
            try:
                ip = str(ipaddress.ip_address(host))
            except ValueError:
                if host == FETCH_HOST or host.endswith(".test"):
                    ip = "93.184.216.34"
        if ip is None:
            return real_getaddrinfo(host, port, family, type, proto,
                                    flags)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 (ip, port or 0))]
    return fake_getaddrinfo


# ------------------------------------------------------------ environment

class ToolEnv:
    def __init__(self, chat, web):
        self.chat = chat
        self.web = web


@pytest.fixture()
def tool_env(client, db, monkeypatch):
    """client を作ってから httpx / DNS / DDGS をフェイクに差し替える
    （test_ai_tool_call_healing_387.py の tool_env の流儀）。"""
    chat = ScriptedChat()
    web = FakeWeb()
    FakeDDGS.results = _default_search_results()
    FakeDDGS.calls = []

    def dispatch(method, url, payload=None):
        if "ai.example.test" in str(url):
            return chat.handle(url, payload)
        return web.handle(method, url)

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None, headers=None, **k):
            return dispatch("POST", url, json)

        def stream(self, method, url, json=None, headers=None, **k):
            # ストリーミング化（#470）: JSON 応答の接続先として返す
            return self.post(url, json=json, headers=headers)

        def close(self):
            pass

        def get(self, url, headers=None, **k):
            return dispatch("GET", url)

        def request(self, method, url, **k):
            return dispatch(method, url, k.get("json"))

    class FakeAsyncClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None, headers=None, **k):
            return dispatch("POST", url, json)

        async def get(self, url, headers=None, **k):
            return dispatch("GET", url)

        async def request(self, method, url, **k):
            return dispatch(method, url, k.get("json"))

    monkeypatch.setattr(httpx, "Client", FakeClient)
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    fake_getaddrinfo = _make_fake_getaddrinfo(socket.getaddrinfo)
    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    import app.core.ai_tools as ai_tools

    if hasattr(ai_tools, "DDGS"):
        monkeypatch.setattr(ai_tools, "DDGS", FakeDDGS)
    if hasattr(ai_tools, "getaddrinfo"):
        monkeypatch.setattr(ai_tools, "getaddrinfo", fake_getaddrinfo)
    if hasattr(ai_tools, "httpx"):
        import types

        fake_httpx = types.SimpleNamespace(
            **{k: getattr(httpx, k) for k in dir(httpx)
               if not k.startswith("__")})
        fake_httpx.Client = FakeClient
        fake_httpx.AsyncClient = FakeAsyncClient
        fake_httpx.get = lambda url, **k: dispatch("GET", url)
        fake_httpx.post = (
            lambda url, **k: dispatch("POST", url, k.get("json")))
        monkeypatch.setattr(ai_tools, "httpx", fake_httpx)
    return ToolEnv(chat, web)


# ------------------------------------------------------------ helpers

def _clean_ai_tables(db):
    for table in ("ai_consultations", "ai_connections", "ai_skills"):
        try:
            db.execute(f"DELETE FROM {table}")
            db.commit()
        except Exception:
            db.rollback()


@pytest.fixture()
def ai_client(client, db):
    _clean_ai_tables(db)
    yield client
    _clean_ai_tables(db)


def _create_connection(client, **overrides):
    payload = {
        "name": CONN_NAME,
        "endpoint": ENDPOINT,
        "api_key": SECRET_KEY,
        "model": MODEL,
        "tools_enabled": True,
    }
    payload.update(overrides)
    r = client.post(CONN_URL, json=payload)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _create_skill(client):
    r = client.post(SKILL_URL, json={"markdown": SKILL_MD})
    assert r.status_code in (200, 201), r.text
    return r.json()


def _setup_consult(ai_client, db):
    seed_settings(db)
    seed_stock_holding(db)
    conn = _create_connection(ai_client)
    skill = _create_skill(ai_client)
    return conn["id"], skill["id"]


def _start_and_wait(client, connection_id, skill_id):
    r = client.post(CONSULT_URL, json={
        "code": CODE, "skill_id": skill_id,
        "connection_id": connection_id, "request": REQUEST_TEXT,
    })
    assert r.status_code in (200, 201), r.text
    cid = r.json()["id"]
    last = None
    for _ in range(100):
        got = client.get(f"{CONSULT_URL}/{cid}")
        assert got.status_code == 200, got.text
        last = got.json()
        if last.get("status") in SUCCEEDED | FAILED:
            return cid, last
        time.sleep(0.05)
    raise AssertionError(f"相談が終端状態になりません: {last!r}")


def _log_rows(db, body, consultation_id=None):
    rows = db.execute(
        "SELECT * FROM app_logs WHERE body = %s", (body,)).fetchall()
    out = []
    for row in rows:
        attrs = row["attributes"]
        if not isinstance(attrs, dict):
            continue
        if (consultation_id is not None
                and attrs.get("consultation_id") != consultation_id):
            continue
        out.append(row)
    return out


def _wait_log_rows(db, body, consultation_id, count=1):
    """終端状態の確定とログ記録の順序に依存しないよう少し待つ。"""
    rows = []
    for _ in range(40):
        rows = _log_rows(db, body, consultation_id)
        if len(rows) >= count:
            return rows
        time.sleep(0.05)
    return rows


def _attrs(row):
    attrs = row["attributes"]
    return attrs if isinstance(attrs, dict) else {}


def _all_tool_contents(chat):
    contents = []
    for payload in chat.calls:
        messages = (payload or {}).get("messages") or []
        for msg in messages:
            if isinstance(msg, dict) and msg.get("role") == "tool":
                content = msg.get("content")
                if isinstance(content, list):
                    content = " ".join(
                        str(c.get("text", c)) if isinstance(c, dict)
                        else str(c) for c in content)
                contents.append(str(content))
    return contents


def _assert_attrs_have_no_content(row, *markers):
    dump = json.dumps(_attrs(row), ensure_ascii=False, default=str)
    for marker in markers:
        assert marker not in dump, (
            f"ログ属性に応答・結果の内容が含まれます: {marker!r} in {dump}")


# ------------------------------------------------------------ 1. round log

def test_round_log_for_structured_tool_round_and_answer_round(
        ai_client, db, tool_env):
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY})
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done

    rows = _wait_log_rows(db, "ai_consultation.round", cid, count=2)
    assert len(rows) == 2, (
        f"ラウンド記録が2件あるはずです: "
        f"{[dict(r['attributes']) for r in rows]}")
    rounds = sorted((_attrs(r) for r in rows),
                    key=lambda a: a.get("round"))
    first, second = rounds
    for attrs in rounds:
        assert attrs.get("consultation_id") == cid, attrs
        assert attrs.get("source") == "structured", attrs
        elapsed = attrs.get("elapsed_seconds")
        assert isinstance(elapsed, (int, float)) and elapsed >= 0, attrs
        assert rows[0]["severity"] == "INFO", rows[0]
    assert first.get("round") == 1, first
    assert first.get("tool_calls_count") == 1, first
    # 構造化ツールコールのみの応答は content を持たないため 0
    assert first.get("response_chars") == 0, first
    assert second.get("round") == 2, second
    assert second.get("tool_calls_count") == 0, second
    assert second.get("response_chars") == len(FINAL_ANSWER), second
    _assert_attrs_have_no_content(rows[0], FINAL_ANSWER, SNIPPET_MARKER)


def test_round_log_marks_text_healing_source(ai_client, db, tool_env):
    tool_env.chat.responder = _text_then_answer(TEXT_CALL_SEARCH)
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done

    rows = _wait_log_rows(db, "ai_consultation.round", cid, count=2)
    assert len(rows) == 2, (
        f"ラウンド記録が2件あるはずです: "
        f"{[dict(r['attributes']) for r in rows]}")
    rounds = sorted((_attrs(r) for r in rows),
                    key=lambda a: a.get("round"))
    first, second = rounds
    assert first.get("round") == 1, first
    assert first.get("source") == "text_healing", (
        f"ヒーリング経由のラウンドは source=text_healing のはずです: "
        f"{first}")
    assert first.get("tool_calls_count") == 1, first
    assert first.get("response_chars") == len(TEXT_CALL_SEARCH), first
    assert second.get("round") == 2, second
    assert second.get("source") == "structured", second
    assert second.get("response_chars") == len(FINAL_ANSWER), second
    _assert_attrs_have_no_content(rows[0], QUERY, TEXT_CALL_SEARCH)


def test_round_log_counts_multiple_tool_calls_in_one_round(
        ai_client, db, tool_env):
    tool_env.chat.responder = _text_then_answer(TEXT_CALLS_BOTH)
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert done.get("tool_calls_count") == 2, done

    rows = _wait_log_rows(db, "ai_consultation.round", cid, count=2)
    rounds = sorted((_attrs(r) for r in rows),
                    key=lambda a: a.get("round"))
    assert len(rounds) == 2, rounds
    first = rounds[0]
    assert first.get("source") == "text_healing", first
    assert first.get("tool_calls_count") == 2, (
        f"1ラウンドで要求されたツール件数は2のはずです: {first}")
    assert first.get("response_chars") == len(TEXT_CALLS_BOTH), first


# ------------------------------------------------------------ 2. unparseable

def test_unparseable_response_logs_warning_with_metadata_only(
        ai_client, db, tool_env):
    """XMLブロック風で構造が壊れた応答は解釈不能として失敗し、
    メタ情報のみの WARNING 記録が残る（Issue #387 の失敗経路）。"""
    content, format_kind = BROKEN_XML, "xml"
    tool_env.chat.responder = (
        lambda n, payload: _answer_payload(content))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, (
        f"解釈できない形式の応答は失敗に確定するはずです: {done!r}")

    rows = _wait_log_rows(db, "ai_consultation.unparseable", cid)
    assert len(rows) == 1, (
        f"解釈不能の記録が1件あるはずです: "
        f"{[dict(r['attributes']) for r in rows]}")
    row = rows[0]
    assert row["severity"] == "WARNING", row
    attrs = _attrs(row)
    assert attrs.get("consultation_id") == cid, attrs
    assert attrs.get("response_chars") == len(content), attrs
    assert attrs.get("format_kind") == format_kind, (
        f"形式の種別は {format_kind} のはずです: {attrs}")
    # 応答本文そのものは記録しない
    _assert_attrs_have_no_content(row, content, "壊れた応答マーカー")


@pytest.mark.parametrize("content", [
    pytest.param(JSON_LIKE_CALL, id="json"),
    pytest.param(OTHER_LIKE_CALL, id="other"),
])
def test_non_xml_text_response_succeeds_without_unparseable_log(
        ai_client, db, tool_env, content):
    """回帰ガード: JSON風・その他のテキスト形式は Issue #387 の
    確定仕様で失敗判定の対象外。Issue #392（ログ追加）でも範囲を
    広げず、通常の最終回答として成功し回答として保存され、
    ai_consultation.unparseable は記録されない。"""
    tool_env.chat.responder = (
        lambda n, payload: _answer_payload(content))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, (
        f"XML以外のテキスト形式は通常の最終回答として"
        f"成功するはずです: {done!r}")
    assert done.get("answer") == content, (
        f"応答が回答として保存されるはずです: {done!r}")

    # 完了サマリの記録まで進んだことを確認してから不在を検証する
    completed = _wait_log_rows(db, "ai_consultation.completed", cid)
    assert len(completed) == 1, completed
    rows = _log_rows(db, "ai_consultation.unparseable", cid)
    assert rows == [], (
        f"対象外の形式で解釈不能の記録が残るはずがありません: "
        f"{[dict(r['attributes']) for r in rows]}")


# ------------------------------------------------------------ 3. summary

def test_completed_summary_includes_rounds_and_usage_totals(
        ai_client, db, tool_env):
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY},
        usages=(_usage(100, 10), _usage(50, 5)))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done

    rows = _wait_log_rows(db, "ai_consultation.completed", cid)
    assert len(rows) == 1, rows
    attrs = _attrs(rows[0])
    assert attrs.get("rounds") == 2, (
        f"完了サマリに完了ラウンド数 rounds=2 があるはずです: {attrs}")
    assert attrs.get("input_tokens") == 150, (
        f"usage の入力トークン合算 150 が記録されるはずです: {attrs}")
    assert attrs.get("output_tokens") == 15, (
        f"usage の出力トークン合算 15 が記録されるはずです: {attrs}")


def test_completed_summary_omits_tokens_when_usage_absent(
        ai_client, db, tool_env):
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY})
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done

    rows = _wait_log_rows(db, "ai_consultation.completed", cid)
    assert len(rows) == 1, rows
    attrs = _attrs(rows[0])
    assert attrs.get("rounds") == 2, attrs
    assert "input_tokens" not in attrs, (
        f"usage が無い場合は input_tokens を記録しないはずです: {attrs}")
    assert "output_tokens" not in attrs, (
        f"usage が無い場合は output_tokens を記録しないはずです: "
        f"{attrs}")


def test_failed_summary_includes_completed_rounds(
        ai_client, db, tool_env):
    """1ラウンド目（ツール実行）完了後にAPIがエラーを返して
    失敗した場合、失敗サマリに完了したラウンド数 1 が残る。"""
    def responder(n, payload):
        if _has_tool_result(payload):
            return _ChatResponse(500, {"error": {"message": "boom"}})
        return _tool_payload("web_search", {"query": QUERY})

    tool_env.chat.responder = responder
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, done

    rows = _wait_log_rows(db, "ai_consultation.failed", cid)
    assert len(rows) == 1, rows
    attrs = _attrs(rows[0])
    assert attrs.get("rounds") == 1, (
        f"失敗サマリに完了ラウンド数 rounds=1 があるはずです: {attrs}")


# ------------------------------------------------------------ 4. tool result size

def test_web_search_tool_log_includes_result_chars(
        ai_client, db, tool_env):
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY})
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done

    contents = _all_tool_contents(tool_env.chat)
    assert len(contents) == 1, contents
    rows = _wait_log_rows(db, "ai_tool.web_search", cid)
    assert len(rows) == 1, rows
    attrs = _attrs(rows[0])
    assert attrs.get("result_chars") == len(contents[0]), (
        f"ai_tool.web_search に結果の文字数 result_chars="
        f"{len(contents[0])} があるはずです: {attrs}")
    _assert_attrs_have_no_content(rows[0], SNIPPET_MARKER, SEARCH_TITLE)


def test_web_fetch_tool_log_includes_result_chars(
        ai_client, db, tool_env):
    tool_env.chat.responder = _tool_once_then_answer(
        "web_fetch", {"url": FETCH_URL})
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done

    contents = _all_tool_contents(tool_env.chat)
    assert len(contents) == 1, contents
    rows = _wait_log_rows(db, "ai_tool.web_fetch", cid)
    assert len(rows) == 1, rows
    attrs = _attrs(rows[0])
    assert attrs.get("result_chars") == len(contents[0]), (
        f"ai_tool.web_fetch に結果の文字数 result_chars="
        f"{len(contents[0])} があるはずです: {attrs}")
    _assert_attrs_have_no_content(rows[0], FETCH_MARKER)


# ------------------------------------------------------------ 5. unparseable round

def test_unparseable_second_round_records_round_and_counts_in_summary(
        ai_client, db, tool_env):
    """レビュー要対応1の回帰テスト: 1ラウンド目=構造化ツールコール、
    2ラウンド目=壊れたXML応答の場合、解釈不能になった2ラウンド目も
    ai_consultation.round に記録され、失敗サマリの rounds に数えられる。

    解釈不能ラウンドの記録の定義（本テストで固定する契約）:
    - source は "text_healing"（構造化 tool_calls ではなくテキスト形式の
      解釈経由であることまでは判明しているため）
    - tool_calls_count は -1（呼び出しを解釈できないため件数は不明で
      あることを表す値。通常のラウンドでは 0 以上の件数が入る）
    また ai_consultation.unparseable にも round 属性が付く。
    """
    def responder(n, payload):
        if _has_tool_result(payload):
            return _answer_payload(BROKEN_XML)
        return _tool_payload("web_search", {"query": QUERY})

    tool_env.chat.responder = responder
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, done

    rows = _wait_log_rows(db, "ai_consultation.round", cid, count=2)
    assert len(rows) == 2, (
        f"解釈不能になったラウンドも含めラウンド記録が2件あるはずです: "
        f"{[dict(r['attributes']) for r in rows]}")
    rounds = sorted((_attrs(r) for r in rows),
                    key=lambda a: a.get("round"))
    first, second = rounds
    assert first.get("round") == 1, first
    assert first.get("source") == "structured", first
    assert first.get("tool_calls_count") == 1, first
    assert second.get("round") == 2, second
    assert second.get("source") == "text_healing", second
    assert second.get("tool_calls_count") == -1, (
        f"解釈不能ラウンドのツール件数は不明を表す -1 のはずです: "
        f"{second}")
    assert second.get("response_chars") == len(BROKEN_XML), second
    _assert_attrs_have_no_content(rows[1], BROKEN_XML, "壊れた応答マーカー")

    unparseable = _wait_log_rows(db, "ai_consultation.unparseable", cid)
    assert len(unparseable) == 1, unparseable
    assert _attrs(unparseable[0]).get("round") == 2, (
        f"解釈不能の記録にも round=2 があるはずです: "
        f"{_attrs(unparseable[0])}")

    failed = _wait_log_rows(db, "ai_consultation.failed", cid)
    assert len(failed) == 1, failed
    assert _attrs(failed[0]).get("rounds") == 2, (
        f"失敗サマリの rounds は解釈不能になったラウンドを含む 2 "
        f"のはずです: {_attrs(failed[0])}")


def test_unparseable_first_round_counts_as_one_round(
        ai_client, db, tool_env):
    """1ラウンド目で形式が崩れた場合も rounds=1 となり、APIエラー等で
    応答が得られなかった場合（rounds=0）と切り分けられる。"""
    tool_env.chat.responder = (
        lambda n, payload: _answer_payload(BROKEN_XML))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, done

    rows = _wait_log_rows(db, "ai_consultation.round", cid, count=1)
    assert len(rows) == 1, (
        f"解釈不能になった1ラウンド目の記録があるはずです: "
        f"{[dict(r['attributes']) for r in rows]}")
    attrs = _attrs(rows[0])
    assert attrs.get("round") == 1, attrs
    assert attrs.get("tool_calls_count") == -1, attrs

    failed = _wait_log_rows(db, "ai_consultation.failed", cid)
    assert len(failed) == 1, failed
    assert _attrs(failed[0]).get("rounds") == 1, (
        f"失敗サマリの rounds は 1 のはずです: {_attrs(failed[0])}")


def test_unparseable_final_generation_after_round_limit_records_round(
        ai_client, db, tool_env):
    """往復上限後（round 11）の最終生成が解釈不能な場合も、その
    ラウンドが記録され失敗サマリの rounds に数えられる。"""
    def responder(n, payload):
        tools = (payload or {}).get("tools")
        names = {(t.get("function") or {}).get("name")
                 for t in tools or []}
        if not tools or names == {"calculate"}:
            # 最終フェーズ（#406: calculate のみ）と再送（ツールなし）
            return _answer_payload(BROKEN_XML)
        return _tool_payload("web_search", {"query": QUERY})

    tool_env.chat.responder = responder
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, done

    rows = _wait_log_rows(db, "ai_consultation.round", cid, count=11)
    assert len(rows) == 11, (
        f"ラウンド記録が11件あるはずです: "
        f"{[dict(r['attributes']) for r in rows]}")
    rounds = sorted((_attrs(r) for r in rows),
                    key=lambda a: a.get("round"))
    last = rounds[-1]
    assert last.get("round") == 11, last
    assert last.get("source") == "text_healing", last
    assert last.get("tool_calls_count") == -1, last
    assert last.get("response_chars") == len(BROKEN_XML), last

    failed = _wait_log_rows(db, "ai_consultation.failed", cid)
    assert len(failed) == 1, failed
    assert _attrs(failed[0]).get("rounds") == 11, (
        f"失敗サマリの rounds は 11 のはずです: {_attrs(failed[0])}")
