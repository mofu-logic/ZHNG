"""Issue #399: AI相談の最終生成がツール呼び出しを返した場合の再送救済。

仕様（Issue #399 本文、本テストで固定する契約）:

1. トリガ: ツール往復の上限（10回）到達後の最終生成の応答が、
   テキスト形式ツールコールとして解釈される場合、または従来
   ロジックで「解釈できない形式」と判定される場合に、再送
   フェーズが1回だけ発動する（#546: 再送内の calculate
   往復は上限の範囲で複数回あり得る）。
2. 再送リクエスト: 最終生成と同じ文脈の末尾に、次の趣旨の明示
   指示を追加したものとする。再送では calculate のみの
   ツール定義を渡す（Issue #546 で更新）。
   - calculate 以外のツールはもう使えないこと
   - これまでに集まった情報だけを使って、文章で回答すること
   - 情報が不足する場合は、その旨と不足している情報を述べること
3. 再送の応答が文章であれば、それを回答として成功確定する。
   再送でも calculate 以外のツール呼び出し等が返れば、
   従来どおり失敗確定する。再送フェーズの発動は1回だけ
   とし、calculate 往復の上限と上限後の確定生成は
   test_ai_final_retry_546.py が定義する。
4. 再送も全体 deadline の対象とし、残り時間がなければ再送せず
   失敗確定する。
5. ログ: 再送の実施と結果を ``ai_consultation.final_retry`` に
   記録する（相談IDと成否。回答本文は含めない）。
6. 範囲外の担保: 通常ラウンド（上限到達前）の解釈不能は従来
   どおり即失敗し再送は発動しない。最終生成が構造化 tool_calls
   で calculate 以外を返すケースは、#406 で再送トリガになった
   （実行されず、calculate のみの再送へ進む）。
   最終生成が通常の文章を返せば再送なしで成功する（回帰ガード）。

フェイク境界（契約）: chat completions は httpx を差し替える
（test_ai_tool_call_healing_387.py の ScriptedChat の流儀）。
ツール実装置は ``app.core.ai_tools`` の ``DDGS``／``httpx``／
``getaddrinfo`` を monkeypatch で差し替える。ログは DB の
app_logs を読んで検証する（test_ai_consultation_logs_392.py の
流儀）。deadline のテストだけは ``_run_with_tools`` を直接呼び、
モジュール内の時刻と API 呼び出しをフェイクに差し替える。

Red の確認（想定）: 現行コードには再送の仕組みが無いため、
救済成功・再送リクエストの指示・final_retry ログのテストは
「最終生成のテキスト形式ツールコールで失敗確定する／再送が
行われない（API呼び出しが11回で止まる）／ログが無い」という
振る舞いの不一致で失敗する想定。セットアップ由来のエラー
（DB 接続等）では失敗しないこと。通常の最終生成成功のテストは
回帰ガードである。なお #406 で、最終生成の構造化 tool_calls
（calculate 以外）も再送トリガに変わった。
"""

import ipaddress
import json
import socket
import time
import types

import httpx
import pytest

from conftest import seed_settings, seed_stock_holding

CONSULT_URL = "/api/v1/ai-consultations"
CONN_URL = "/api/v1/ai-connections"
SKILL_URL = "/api/v1/ai-skills"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-final-retry-key-399"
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
RETRY_ANSWER = "## 結論（再送）\n\n集まった情報の範囲で回答します。\n"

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

TEXT_CALL_SEARCH = (
    "<tool_call>\n"
    "<function=web_search>\n"
    "<parameter=query>\n"
    f"{QUERY}\n"
    "</parameter>\n"
    "</function>\n"
    "</tool_call>"
)

# XMLブロック風だが構造が壊れていて解釈できない応答（#392 の流儀）
BROKEN_XML = (
    "<tool_call>\n<function=web_search>\n<parameter=query>\n"
    "壊れた応答マーカー\n</parameter>\n</function>\n"
)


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


def _tool_payload(name, arguments, call_id="call_1"):
    return {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(arguments)},
        }],
    }}]}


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


def _rounds_then_final(final_first, retry_response=None):
    """往復10回は構造化ツールコールを返し続け、最終フェーズ
    （#406: calculate のみの最終生成→#546: calculate のみの
    再送）の順に
    final_first / retry_response を返す。"""
    state = {"final_calls": 0}

    def responder(n, payload):
        tools = (payload or {}).get("tools")
        names = {(t.get("function") or {}).get("name")
                 for t in tools or []}
        if tools and names != {"calculate"}:
            return _tool_payload("web_search", {"query": QUERY},
                                 call_id=f"call_{n}")
        state["final_calls"] += 1
        if state["final_calls"] == 1:
            return final_first
        return retry_response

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


def _payload_text(payload):
    parts = []
    for msg in (payload or {}).get("messages") or []:
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            parts.append(msg["content"])
    return "\n".join(parts)


def _assert_retry_instruction(final_payload, retry_payload):
    """再送リクエストは最終生成と同じ文脈の末尾に、明示指示が
    追加されたものであること（追加分に3つの趣旨が含まれる）。"""
    retry_tool_names = [
        (t.get("function") or {}).get("name")
        for t in (retry_payload or {}).get("tools") or []]
    assert retry_tool_names == ["calculate"], (
        f"再送のツール定義は calculate のみのはずです: "
        f"{retry_tool_names}")
    final_text = _payload_text(final_payload)
    retry_text = _payload_text(retry_payload)
    final_lines = set(final_text.splitlines())
    extra = "\n".join(
        line for line in retry_text.splitlines()
        if line not in final_lines)
    assert extra.strip(), (
        "再送リクエストに最終生成の文脈への追加がありません")
    assert "calculate" in extra and (
        "だけ" in extra or "以外" in extra
        or "使え" in extra or "使わ" in extra), (
        f"再送指示に「calculate 以外のツールは使えない」趣旨が"
        f"ありません: {extra!r}")
    assert "文章" in extra or "テキスト" in extra, (
        f"再送指示に「文章で回答する」趣旨がありません: {extra!r}")
    assert "不足" in extra, (
        f"再送指示に「不足する場合はその旨と不足情報を述べる」"
        f"趣旨がありません: {extra!r}")


# ------------------------------------------------------------ log helpers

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


def _attrs_dump(row):
    return json.dumps(_attrs(row), ensure_ascii=False, default=str)


def _assert_final_retry_log(db, cid, success):
    rows = _wait_log_rows(db, "ai_consultation.final_retry", cid)
    assert len(rows) == 1, (
        f"再送ログ ai_consultation.final_retry が1件あるはずです: "
        f"{[_attrs(r) for r in rows]}")
    dump = _attrs_dump(rows[0]).lower()
    if success:
        tokens = ("succeed", "success", "ok", "true", "成功")
    else:
        tokens = ("fail", "false", "失敗", "エラー")
    assert any(t in dump for t in tokens), (
        f"再送ログに成否が記録されていません: {dump}")
    # 回答本文はログに含めない
    assert RETRY_ANSWER not in _attrs_dump(rows[0])
    assert FINAL_ANSWER not in _attrs_dump(rows[0])


# ------------------------------------------------------------ 1. rescue success

def test_final_retry_rescues_text_tool_call(ai_client, db, tool_env):
    """最終生成がテキスト形式ツールコールを返し、再送で文章が
    返れば成功確定し、再送の応答が回答になる。"""
    tool_env.chat.responder = _rounds_then_final(
        _answer_payload(TEXT_CALL_SEARCH),
        _answer_payload(RETRY_ANSWER))
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert _answer_text(done) == RETRY_ANSWER, done
    # 往復10回＋最終生成1回＋再送1回
    assert len(tool_env.chat.calls) == 12, (
        f"API呼び出しは12回のはずです: {len(tool_env.chat.calls)}")
    # 再送のツールコールは実行されない（実行は上限の10回まで）
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    assert done.get("tool_calls_count") == 10, done
    # 再送リクエストの末尾に明示指示が追加されていること
    _assert_retry_instruction(
        tool_env.chat.calls[10], tool_env.chat.calls[11])


def test_final_retry_rescues_unparseable_final_generation(
        ai_client, db, tool_env):
    """最終生成が「解釈できない形式」と判定される応答でも、
    再送で文章が返れば成功確定する。"""
    tool_env.chat.responder = _rounds_then_final(
        _answer_payload(BROKEN_XML),
        _answer_payload(RETRY_ANSWER))
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert _answer_text(done) == RETRY_ANSWER, done
    assert len(tool_env.chat.calls) == 12, (
        f"API呼び出しは12回のはずです: {len(tool_env.chat.calls)}")
    _assert_retry_instruction(
        tool_env.chat.calls[10], tool_env.chat.calls[11])


# ------------------------------------------------------------ 2. retry fails

def test_final_retry_only_once_when_retry_returns_tool_call(
        ai_client, db, tool_env):
    """再送でもテキスト形式ツールコールが返れば従来どおり失敗
    確定し、再送は1回だけ（2回目の再送はしない）。"""
    tool_env.chat.responder = _rounds_then_final(
        _answer_payload(TEXT_CALL_SEARCH),
        _answer_payload(TEXT_CALL_SEARCH))
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, done
    # 再送内の許可外ツールは再送内専用の理由文になる（#546）
    assert "最終再送でcalculate以外のツール呼び出し" in (
        _error_text(done)), _error_text(done)
    assert "上限到達" not in _error_text(done), _error_text(done)
    assert len(tool_env.chat.calls) == 12, (
        f"再送は1回だけのはずです（API呼び出し12回）: "
        f"{len(tool_env.chat.calls)}")
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls


def test_final_retry_only_once_when_retry_is_unparseable(
        ai_client, db, tool_env):
    """再送でも解釈できない形式が返れば従来どおり失敗確定し、
    再送は1回だけ。"""
    tool_env.chat.responder = _rounds_then_final(
        _answer_payload(TEXT_CALL_SEARCH),
        _answer_payload(BROKEN_XML))
    conn_id, skill_id = _setup_consult(ai_client, db)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, done
    assert UNPARSEABLE in _error_text(done), _error_text(done)
    assert len(tool_env.chat.calls) == 12, (
        f"再送は1回だけのはずです（API呼び出し12回）: "
        f"{len(tool_env.chat.calls)}")


# ------------------------------------------------------------ 3. deadline

def test_final_retry_skipped_when_deadline_exhausted(monkeypatch):
    """deadline の残り時間がない場合は再送せず失敗確定する。

    ``_run_with_tools`` を直接呼び、モジュール内の時刻をフェイク
    時計に差し替える。最終生成の応答時点で時計を deadline の
    先へ進めるため、再送の余地はない。"""
    import app.core.ai_consultation as mod

    fake_now = [1000.0]
    monkeypatch.setattr(
        mod, "time",
        types.SimpleNamespace(monotonic=lambda: fake_now[0]))

    calls = []

    def fake_timed(connection, messages, stats, tools=None,
                   timeout=None, is_cancelled=None):
        calls.append({"tools": tools, "messages": list(messages)})
        names = {(t.get("function") or {}).get("name")
                 for t in tools or []}
        if tools and names != {"calculate"}:
            return _tool_payload("web_search", {"query": QUERY}), 0.1
        # 最終生成: テキスト形式ツールコールを返し、時刻を使い切る
        fake_now[0] = 1000.0 + 100000.0
        return _answer_payload(TEXT_CALL_SEARCH), 0.1

    monkeypatch.setattr(mod, "_timed_post_chat", fake_timed)
    monkeypatch.setattr(
        mod, "execute_tool", lambda *a, **k: "ツール結果")

    connection = {
        "endpoint": ENDPOINT, "api_key": SECRET_KEY,
        "model": MODEL, "timeout_seconds": 600,
    }
    messages = [
        {"role": "system", "content": "指示"},
        {"role": "user", "content": "文脈"},
    ]
    with pytest.raises(RuntimeError):
        mod._run_with_tools(
            connection, messages, 1, fake_now[0], [0], mod._new_stats())
    assert len(calls) == 11, (
        f"再送せず最終生成で止まるはずです: {len(calls)}")


# ------------------------------------------------------------ 4. logs

def test_final_retry_log_records_success_without_answer(
        ai_client, db, tool_env):
    tool_env.chat.responder = _rounds_then_final(
        _answer_payload(TEXT_CALL_SEARCH),
        _answer_payload(RETRY_ANSWER))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    _assert_final_retry_log(db, cid, success=True)


def test_final_retry_log_records_failure_without_answer(
        ai_client, db, tool_env):
    tool_env.chat.responder = _rounds_then_final(
        _answer_payload(TEXT_CALL_SEARCH),
        _answer_payload(TEXT_CALL_SEARCH))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, done
    _assert_final_retry_log(db, cid, success=False)


# ------------------------------------------------------------ 5. no trigger in normal rounds

def test_unparseable_normal_round_fails_without_retry(
        ai_client, db, tool_env):
    """通常ラウンド（上限到達前）の解釈不能は従来どおり即失敗し、
    再送は発動しない（リマインダー追加などの範囲外もしない）。"""
    tool_env.chat.responder = (
        lambda n, payload: _answer_payload(BROKEN_XML))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, done
    assert UNPARSEABLE in _error_text(done), _error_text(done)
    assert len(tool_env.chat.calls) == 1, (
        f"通常ラウンドの解釈不能では再送しないはずです: "
        f"{len(tool_env.chat.calls)}")
    assert _log_rows(db, "ai_consultation.final_retry", cid) == []


# ------------------------------------------------------------ 6. regression guards

def test_final_generation_structured_non_calculate_retries(
        ai_client, db, tool_env):
    """最終生成が構造化 tool_calls で calculate 以外を返すケースは、
    #406 で再送トリガになった。ツールは実行されず、
    calculate のみの再送の文章で成功確定する。"""
    tool_env.chat.responder = _rounds_then_final(
        _tool_payload("web_search", {"query": QUERY},
                      call_id="call_final"),
        _answer_payload(RETRY_ANSWER))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, (
        f"最終生成の構造化 web_search は再送で救済されるはずです: "
        f"{done!r}")
    assert _answer_text(done) == RETRY_ANSWER, done
    # 往復10回＋最終生成1回＋再送1回
    assert len(tool_env.chat.calls) == 12, (
        f"再送が1回発動するはずです: {len(tool_env.chat.calls)}")
    # 最終生成の web_search は実行されない（実行は上限の10回まで）
    assert len(FakeDDGS.calls) == 10, FakeDDGS.calls
    assert done.get("tool_calls_count") == 10, done
    _assert_retry_instruction(
        tool_env.chat.calls[10], tool_env.chat.calls[11])
    _assert_final_retry_log(db, cid, success=True)


def test_final_generation_plain_answer_succeeds_without_retry(
        ai_client, db, tool_env):
    """最終生成が通常の文章を返せば、再送なしで成功する。"""
    tool_env.chat.responder = _rounds_then_final(
        _answer_payload(FINAL_ANSWER),
        _answer_payload(RETRY_ANSWER))
    conn_id, skill_id = _setup_consult(ai_client, db)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert _answer_text(done) == FINAL_ANSWER, done
    assert len(tool_env.chat.calls) == 11, (
        f"再送は発動しないはずです: {len(tool_env.chat.calls)}")
    assert _log_rows(db, "ai_consultation.final_retry", cid) == []
