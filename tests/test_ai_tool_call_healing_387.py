"""Issue #387: AI相談のテキスト形式ツールコール解釈（ヒーリング）。

仕様（Issue #387 本文と相談 id=28 の実例、本テストで固定する契約）:
モデル（Qwen系）がツール呼び出しを構造化 tool_calls ではなく
次のようなテキスト形式 XML で content に返すことがある。

    <tool_call>
    <function=web_search>
    <parameter=query>
    1301 極洋 減価償却費 30億円
    </parameter>
    </function>
    </tool_call>

今回の対応対象はこの形式だけであり、契約は次のとおり:

1. ヒーリング成功: ツール有効な相談で、chat 応答の content が
   tool_call ブロックのみで構成される場合、それを解釈して
   構造化ツールコールと同じ経路（app.core.ai_tools.execute_tool）
   で実行する。次の応答の散文が最終回答となり、相談は succeeded、
   tool_calls_count に解釈した呼び出し数が加算される。
2. 散文混在は対象外: content に散文と tool_call ブロックが
   混在する場合はヒーリングせず、その content がそのまま
   最終回答になる（ツールは実行されず tool_calls_count は
   増えない）。
3. 解釈・検証できない場合は失敗: content が tool_call ブロック
   のみで構成されるのに、(a) 関数名がホワイトリスト
   （web_search／web_fetch）外、(b) 必須パラメータ
   （web_search=query、web_fetch=url）が無い・空、
   (c) XML構造が壊れている、のいずれかの場合は、相談を
   成功扱いにせず失敗として確定し、理由（error）に
   「解釈できない形式」を含む文言が残る。ツールは実行されない。
4. 往復上限到達後の最終生成ガード: ツール往復が上限10回に
   達した後の最終生成（tools 無し）の応答が tool_call ブロック
   のみで構成される場合は、成功扱いにせず失敗として確定する。
5. パーサの単位契約: 新規モジュール
   ``app.core.ai_tool_call_text`` の
   ``parse_text_tool_calls(content)`` を想定する。戻り値は、
   tool_call ブロックのみでない content では None、解釈可能な
   場合は ``{"name": str, "arguments": dict}`` のリスト、
   tool_call ブロックのみなのに解釈・検証できない場合は
   ValueError を送出する。ホワイトリストと必須パラメータの正は
   ``app.core.ai_tools.TOOL_DEFINITIONS``（required フィールド）
   から引く想定。

フェイク境界（契約）: chat completions は httpx を差し替える
（test_ai_builtin_tools_379.py の ScriptedChat の流儀）。
ツール実装置は ``app.core.ai_tools`` の ``DDGS``／``httpx``／
``getaddrinfo`` を monkeypatch で差し替える。実ネットワーク・
実時刻には依存しない。

Red の確認（想定）: 現行コードにはテキスト形式の解釈も
ai_tool_call_text モジュールも無いため、単位テストはモジュール
不在（ImportError）、振る舞いテストは「XML がそのまま最終回答に
なり成功扱いになる／ツールが実行されない／tool_calls_count が
増えない」という振る舞いの不一致で失敗する想定。セットアップ
由来のエラー（DB 接続等）では失敗しないこと。散文混在の
テスト（契約2）は現行でも成立する回帰ガードである。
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
SECRET_KEY = "test-only-healing-key-387"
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
UNPARSEABLE = "解釈できない形式"

# 相談 id=28 の実例そのままの形式（検索＋取得の2件）
TEXT_CALLS_BOTH = (
    "<tool_call>\n"
    "<function=web_search>\n"
    "<parameter=query>\n"
    f"{QUERY}\n"
    "</parameter>\n"
    "</function>\n"
    "</tool_call>\n"
    "<tool_call>\n"
    "<function=web_fetch>\n"
    "<parameter=url>\n"
    f"{FETCH_URL}\n"
    "</parameter>\n"
    "</function>\n"
    "</tool_call>"
)

TEXT_CALL_SEARCH = (
    "<tool_call>\n"
    "<function=web_search>\n"
    "<parameter=query>\n"
    f"{QUERY}\n"
    "</parameter>\n"
    "</function>\n"
    "</tool_call>"
)


def _text_call(name, params):
    """(関数名, {パラメータ名: 値}) からテキスト形式を組み立てる。"""
    parts = ["<tool_call>", f"<function={name}>"]
    for key, value in params.items():
        parts.append(f"<parameter={key}>")
        parts.append(str(value))
        parts.append("</parameter>")
    parts.append("</function>")
    parts.append("</tool_call>")
    return "\n".join(parts)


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


def _answer_payload(text=FINAL_ANSWER):
    return {"choices": [{"message": {"role": "assistant",
                                     "content": text}}]}


def _text_payload(text):
    return _answer_payload(text)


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


def _text_then_answer(text, answer=FINAL_ANSWER):
    """1回目はテキスト形式を返し、ツール結果を受けたら散文を返す。"""
    def responder(n, payload):
        if _has_tool_result(payload):
            return _answer_payload(answer)
        return _text_payload(text)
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
                # 対象ホストだけ公開IPに解決し、それ以外（DBの
                # ホスト名など）は実解決に委ねる（379 の流儀）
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
    （test_ai_builtin_tools_379.py の tool_env の流儀）。"""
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


def _error_text(item):
    value = item.get("error") or item.get("failure_reason")
    return str(value) if value is not None else ""


def _answer_text(item):
    value = item.get("answer")
    return str(value) if value is not None else ""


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


def _assert_no_tool_executed(tool_env):
    assert FakeDDGS.calls == [], (
        f"web_search が実行されています: {FakeDDGS.calls}")
    assert tool_env.web.calls == [], (
        f"web_fetch が実行されています: {tool_env.web.calls}")


# ------------------------------------------------------------ parser unit

def _parse(content):
    from app.core.ai_tool_call_text import parse_text_tool_calls

    return parse_text_tool_calls(content)


def test_parser_returns_none_for_plain_prose():
    assert _parse("## 結論\n\n保有継続が妥当です。") is None


def test_parser_returns_none_for_empty_and_blank():
    assert _parse("") is None
    assert _parse("  \n  ") is None


def test_parser_returns_none_for_prose_mixed_with_tool_call():
    mixed = f"調べます。\n{TEXT_CALL_SEARCH}\n以上です。"
    assert _parse(mixed) is None


def test_parser_parses_single_web_search():
    result = _parse(TEXT_CALL_SEARCH)
    assert result == [
        {"name": "web_search", "arguments": {"query": QUERY}}]


def test_parser_parses_multiple_calls_in_order():
    result = _parse(TEXT_CALLS_BOTH)
    assert result == [
        {"name": "web_search", "arguments": {"query": QUERY}},
        {"name": "web_fetch", "arguments": {"url": FETCH_URL}},
    ]


def test_parser_strips_surrounding_whitespace_of_values():
    content = _text_call("web_fetch", {"url": f"\n  {FETCH_URL}  \n"})
    result = _parse(f"\n{content}\n")
    assert result == [
        {"name": "web_fetch", "arguments": {"url": FETCH_URL}}]


@pytest.mark.parametrize("content", [
    # (a) ホワイトリスト外の関数名
    _text_call("web_delete", {"query": "x"}),
    _text_call("shell_exec", {"query": "x"}),
    # (b) 必須パラメータが無い
    "<tool_call>\n<function=web_search>\n</function>\n</tool_call>",
    "<tool_call>\n<function=web_fetch>\n</function>\n</tool_call>",
    # (b) 必須パラメータが空
    _text_call("web_search", {"query": "   "}),
    _text_call("web_fetch", {"url": ""}),
    # (c) XML構造が壊れている（閉じタグ欠落・対応不一致）
    "<tool_call>\n<function=web_search>\n<parameter=query>\n"
    "壊れた\n</parameter>\n</function>\n",
    "<tool_call>\n<function=web_search>\n<parameter=query>\n"
    "壊れた\n</parameter>\n</tool_call>",
    "<tool_call>\n<function=web_search>\n<parameter=query>\n"
    "壊れた\n</function>\n</tool_call>",
])
def test_parser_raises_value_error_for_unparseable(content):
    with pytest.raises(ValueError):
        _parse(content)


# ------------------------------------------------------------ healing success

def test_healing_executes_search_and_fetch_then_answers(
        ai_client, db, tool_env):
    tool_env.chat.responder = _text_then_answer(TEXT_CALLS_BOTH)
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert _answer_text(done) == FINAL_ANSWER, done
    # フェイクの検索・取得が解釈した引数で呼ばれたこと
    assert [c["query"] for c in FakeDDGS.calls] == [QUERY], (
        FakeDDGS.calls)
    assert tool_env.web.calls == [FETCH_URL], tool_env.web.calls
    # ツール結果がモデルへ tool ロールで返ったこと
    contents = _all_tool_contents(tool_env.chat)
    assert len(contents) == 2, contents
    assert any(SEARCH_TITLE in c for c in contents), contents
    assert any(FETCH_MARKER in c for c in contents), contents
    assert done.get("tool_calls_count") == 2, done


def test_healing_executes_single_search(ai_client, db, tool_env):
    tool_env.chat.responder = _text_then_answer(TEXT_CALL_SEARCH)
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert _answer_text(done) == FINAL_ANSWER, done
    assert [c["query"] for c in FakeDDGS.calls] == [QUERY]
    assert tool_env.web.calls == []
    assert done.get("tool_calls_count") == 1, done


# ------------------------------------------------------------ prose mixed

@pytest.mark.parametrize("mixed", [
    "まず調べます。\n" + TEXT_CALL_SEARCH,
    TEXT_CALL_SEARCH + "\n以上が調べた結果です。",
    "前置きです。\n" + TEXT_CALL_SEARCH + "\n後書きです。",
])
def test_prose_mixed_content_is_not_healed(ai_client, db, tool_env,
                                           mixed):
    tool_env.chat.responder = lambda n, payload: _text_payload(mixed)
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert _answer_text(done) == mixed, done
    _assert_no_tool_executed(tool_env)
    assert done.get("tool_calls_count") in (0, None), done


# ------------------------------------------------------------ unparseable fails

@pytest.mark.parametrize("content", [
    # (a) ホワイトリスト外の関数名
    _text_call("web_delete", {"query": "x"}),
    # (b) 必須パラメータが無い・空
    "<tool_call>\n<function=web_search>\n</function>\n</tool_call>",
    _text_call("web_fetch", {"url": "   "}),
    # (c) XML構造が壊れている
    "<tool_call>\n<function=web_search>\n<parameter=query>\n"
    "壊れた\n</parameter>\n</function>\n",
])
def test_unparseable_text_call_fails_consultation(
        ai_client, db, tool_env, content):
    tool_env.chat.responder = lambda n, payload: _text_payload(content)
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, (
        f"解釈できないテキスト形式は失敗に確定するはずです: {done!r}")
    assert UNPARSEABLE in _error_text(done), (
        f"失敗理由に「{UNPARSEABLE}」を含む文言が残るはずです: "
        f"{_error_text(done)!r}")
    _assert_no_tool_executed(tool_env)
    assert done.get("tool_calls_count") in (0, None), done


# ------------------------------------------------------------ final generation guard

def test_final_generation_after_limit_rejects_text_tool_call(
        ai_client, db, tool_env):
    """往復上限10回まではテキスト形式を解釈して実行し続け、
    上限到達後の最終生成（tools 無し）がテキスト形式のみを
    返した場合は成功扱いにせず失敗として確定する。"""
    def responder(n, payload):
        tools = (payload or {}).get("tools")
        if not tools:
            # ツール無しの最終生成フェーズ
            return _text_payload(TEXT_CALL_SEARCH)
        return _text_payload(TEXT_CALL_SEARCH)

    tool_env.chat.responder = responder
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, (
        f"最終生成のテキスト形式ツールコールは成功扱いにせず"
        f"失敗に確定するはずです: {done!r}")
    assert _answer_text(done) != TEXT_CALL_SEARCH, done
    # 上限までの往復でツールが実行されていること
    assert len(FakeDDGS.calls) >= 1, FakeDDGS.calls
