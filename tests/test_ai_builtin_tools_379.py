"""Issue #379: AI相談のアプリ内蔵ツール（web_search / web_fetch）。

仕様（Issue #379 本文と、テスト作成時に固定した命名契約）:
1. ツール定義: AI相談の実行で OpenAI 標準 tools 形式の
   ``web_search``（引数 query、ddgs で検索しタイトル／URL／
   スニペットのリストを最大8件返す）と ``web_fetch``（引数 url、
   httpx で取得し trafilatura で本文抽出、最大20,000字で切り
   その旨を結果に明記）をアプリが提供する。
   ※ #395 で read_result（引数 result_id／offset、保存済み
   web_fetch 結果の分割読み取り）も追加された。
2. 有効化は AIモデル接続ごとのトグル「Webの情報を参照する」
   （DB: ``ai_connections.tools_enabled``、boolean、既定 false。
   マイグレーション 0011 で追加）。OFF時は tools を送らない。
   ONでもモデルが tool_calls を返さなければ単発相談として成立する。
3. 実行ループ: ツール往復上限10回。上限到達時はツール無しで
   最終回答生成を1回試み、失敗したら相談を失敗として確定する。
4. SSRF対策: http/https のみ。名前解決後のIPがプライベート／
   ループバック／リンクローカル等なら拒否。リダイレクト先でも再判定。
5. ログ: ツール実行を ``ai_tool.web_search`` / ``ai_tool.web_fetch``
   イベントで記録（属性: consultation_id、query または url、
   success、失敗時は reason。本文・検索結果の内容は含めない）。
   相談レコードに ``ai_consultations.tool_calls_count``
   （integer、既定 0）を持たせ、応答（consultation_out）と
   相談ページ（回数のみ）に出す。
6. 設定画面: 接続ダイアログ内に name="tools_enabled" の
   チェックボックスがあり、編集ボタンの data 属性に現在値が載り、
   開いたダイアログに反映される。一覧表には列を追加しない
   （#375 の現行列構成を維持）。

フェイク境界（契約）: ツールの実装置き場所は新規モジュール
``web/app/core/ai_tools.py`` とし、``app.core.ai_tools`` の
``DDGS`` / ``httpx`` / 名前解決（``socket.getaddrinfo`` 相当）を
monkeypatch で差し替える。chat completions 側は既存テスト
（test_ai_consultation_exec.py）の流儀で httpx を差し替える。
実ネットワーク・実時刻には依存しない。

Red の確認（想定）: 現行コードには tools_enabled 列も入力・応答
項目も ai_tools モジュールも実行ループも無いため、マイグレーション
系は列・ファイル不在、API 系は tools_enabled 不在、実行系は
tools が送られない／ツールが実行されないことで失敗する想定。
セットアップ由来のエラー（DB 接続等）では失敗しないこと。
"""

import ipaddress
import json
import re
import socket
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest

from conftest import seed_settings, seed_stock_holding

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
MIGRATIONS_DIR = WEB_DIR / "migrations"

CONSULT_URL = "/api/v1/ai-consultations"
CONN_URL = "/api/v1/ai-connections"
SKILL_URL = "/api/v1/ai-skills"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-tools-key-379"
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

QUERY = "検索クエリマーカー決算"
SEARCH_TITLE = "検索結果タイトルマーカー"
SNIPPET_MARKER = "スニペット本文マーカー秘密"
RESULT_URL = "https://result.example.test/page1"

PUBLIC_HOST = "public.example.test"
PUBLIC_URL = f"https://{PUBLIC_HOST}/article"
FETCH_MARKER = "取得本文マーカー株式分析"
LONG_HOST = "long.example.test"
LONG_URL = f"https://{LONG_HOST}/long"
REDIRECT_HOST = "redirect.example.test"
REDIRECT_URL = f"https://{REDIRECT_HOST}/go"
PRIVATE_HOST = "private.example.test"
PRIVATE_URL = f"https://{PRIVATE_HOST}/secret"
PRIVATE_IP_URL = "http://192.168.1.10/secret"

SUCCEEDED = {"succeeded", "success", "completed", "done", "complete",
             "ok", "完了", "成功"}
FAILED = {"failed", "failure", "error", "失敗", "エラー"}

REJECT_RE = re.compile(
    r"拒否|プライベート|private|許可されて|許可でき|SSRF|"
    r"アクセスでき|取得でき|blocked|forbidden|not allowed",
    re.I,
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
    """chat completions の応答をテストごとに差し替えるフェイク。

    responder(call_index, payload) が応答 payload（dict）を返す。
    例外を投げればそのまま伝播し、_ChatResponse を返せばそれを使う。
    """

    def __init__(self):
        self.calls = []  # 送信 payload の列
        self.responder = lambda n, payload: _answer_payload()

    def handle(self, url, payload):
        self.calls.append(payload)
        result = self.responder(len(self.calls), payload)
        if isinstance(result, _ChatResponse):
            return result
        return _ChatResponse(200, result)


def _tool_once_then_answer(name, arguments, answer=FINAL_ANSWER):
    def responder(n, payload):
        messages = (payload or {}).get("messages") or []
        if any(isinstance(m, dict) and m.get("role") == "tool"
               for m in messages):
            return _answer_payload(answer)
        return _tool_payload(name, arguments)
    return responder


def _always_tool(name, arguments):
    def responder(n, payload):
        messages = (payload or {}).get("messages") or []
        has_tool = any(isinstance(m, dict) and m.get("role") == "tool"
                       for m in messages)
        tools = (payload or {}).get("tools")
        names = {(t.get("function") or {}).get("name")
                 for t in tools or []}
        if has_tool and (not tools or names == {"calculate"}):
            # 最終生成フェーズ（#406: calculate のみ）
            return _answer_payload()
        return _tool_payload(name, arguments, call_id=f"call_{n}")
    return responder


# ------------------------------------------------------------ fake web

def _article_html(marker=FETCH_MARKER, extra_paras=3):
    paras = "".join(
        f"<p>{marker}に関する本文です。"
        "株式の分析では事実の確認が重要であり、決算短信や適時開示を"
        "丁寧に読み解くことで判断の精度が高まります。"
        f"これは段落{i}です。</p>"
        for i in range(extra_paras)
    )
    return (
        "<html><head><title>記事タイトル</title></head><body>"
        f"<article><h1>{marker}</h1>{paras}</article>"
        "</body></html>"
    )


def _long_html():
    paras = []
    for i in range(220):
        paras.append(
            f"<p>段落番号{i}番目の本文です。市場の動向、企業の業績、"
            "配当政策、株主優待の内容など、多角的な観点から検討を"
            "重ねることが長期投資では欠かせません。加えて金利や"
            "為替の変動も評価に影響するため注意が必要です。</p>"
        )
    return (
        "<html><head><title>長い記事</title></head><body><article>"
        + "".join(paras) + "</article></body></html>"
    )


class FakeWeb:
    """web_fetch 用 HTTP のフェイク。取得した URL を記録する。"""

    def __init__(self):
        self.calls = []  # 取得 URL の列
        self.pages = {
            PUBLIC_HOST: _article_html(),
            LONG_HOST: _long_html(),
        }

    def handle(self, method, url):
        self.calls.append(url)
        host = urlparse(url).hostname or ""
        if host == REDIRECT_HOST:
            return httpx.Response(
                302,
                headers={"Location": PRIVATE_URL},
                request=httpx.Request(method, url),
            )
        if host in self.pages:
            return httpx.Response(
                200,
                content=self.pages[host].encode("utf-8"),
                headers={"Content-Type": "text/html; charset=utf-8"},
                request=httpx.Request(method, url),
            )
        return httpx.Response(
            404, text="not found",
            request=httpx.Request(method, url),
        )


# ------------------------------------------------------------ fake DDGS

class FakeDDGS:
    """ddgs の DDGS クラスのフェイク（クラス属性でテストが制御）。"""

    results = []
    error = None
    calls = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _run(self, query, max_results=None, **kwargs):
        FakeDDGS.calls.append(
            {"query": query, "max_results": max_results})
        if FakeDDGS.error is not None:
            raise FakeDDGS.error
        results = list(FakeDDGS.results)
        if max_results:
            results = results[:max_results]
        return results

    def text(self, query, **kwargs):
        return self._run(query, **kwargs)

    def search(self, query, **kwargs):
        return self._run(query, **kwargs)


def _default_search_results(count=3):
    return [
        {
            "title": f"{SEARCH_TITLE}{i}",
            "href": f"https://result.example.test/page{i}",
            "body": f"{SNIPPET_MARKER}{i}の内容です",
        }
        for i in range(1, count + 1)
    ]


# ------------------------------------------------------------ fake DNS

_HOST_IPS = {
    PUBLIC_HOST: "93.184.216.34",
    LONG_HOST: "93.184.216.34",
    REDIRECT_HOST: "93.184.216.35",
    PRIVATE_HOST: "192.168.1.10",
    "result.example.test": "93.184.216.34",
    "ai.example.test": "93.184.216.34",
}


def _make_fake_getaddrinfo(real_getaddrinfo):
    def fake_getaddrinfo(host, port, family=0, type=0, proto=0,
                         flags=0):
        ip = None
        if isinstance(host, str):
            try:
                ip = str(ipaddress.ip_address(host))
            except ValueError:
                ip = _HOST_IPS.get(host)
                if ip is None and (host.endswith(".test")
                                   or host.endswith(".example.test")):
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
    """client を作ってから httpx / DNS / DDGS をフェイクに差し替える。

    chat completions と web_fetch は URL で振り分ける単一の
    フェイククライアントが担う（ai_tools が httpx モジュール経由で
    取得する場合も、グローバル差し替えと ai_tools.httpx 差し替えの
    両方で同じフェイクに届く）。
    """
    chat = ScriptedChat()
    web = FakeWeb()
    FakeDDGS.results = _default_search_results()
    FakeDDGS.error = None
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

    # ai_tools モジュール側のフェイク境界（存在する場合のみ差し替える。
    # 不在の場合は各テストが _require_ai_tools で明示的に失敗させる）
    try:
        import app.core.ai_tools as ai_tools
    except Exception:
        ai_tools = None
    if ai_tools is not None:
        if hasattr(ai_tools, "DDGS"):
            monkeypatch.setattr(ai_tools, "DDGS", FakeDDGS)
        if hasattr(ai_tools, "getaddrinfo"):
            monkeypatch.setattr(ai_tools, "getaddrinfo",
                                fake_getaddrinfo)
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


def _require_ai_tools():
    try:
        import app.core.ai_tools as ai_tools
    except Exception as e:
        raise AssertionError(
            "app.core.ai_tools モジュールがありません"
            f"（ツールの実装置き場所の契約）: {e}")
    assert hasattr(ai_tools, "DDGS"), (
        "app.core.ai_tools に DDGS（フェイク境界）がありません")
    assert hasattr(ai_tools, "httpx"), (
        "app.core.ai_tools に httpx（フェイク境界）がありません")
    return ai_tools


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
    }
    payload.update(overrides)
    return client.post(CONN_URL, json=payload)


def _create_skill(client):
    r = client.post(SKILL_URL, json={"markdown": SKILL_MD})
    assert r.status_code in (200, 201), r.text
    return r.json()


def _stored(db, sql, params=()):
    try:
        row = db.execute(sql, params).fetchone()
    except Exception:
        db.rollback()
        raise AssertionError(
            f"DB列がありません（クエリ失敗）: {sql}")
    return row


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


def _setup_consult(ai_client, db, **conn_overrides):
    seed_stock_holding(db)
    conn = _create_connection(ai_client, **conn_overrides)
    assert conn.status_code == 201, conn.text
    skill = _create_skill(ai_client)
    return conn.json()["id"], skill["id"]


def _tool_messages(payload):
    messages = (payload or {}).get("messages") or []
    return [m for m in messages
            if isinstance(m, dict) and m.get("role") == "tool"]


def _all_tool_contents(chat):
    contents = []
    for payload in chat.calls:
        for msg in _tool_messages(payload):
            content = msg.get("content")
            if isinstance(content, list):
                content = " ".join(
                    str(c.get("text", c)) if isinstance(c, dict)
                    else str(c) for c in content)
            contents.append(str(content))
    return contents


def _tool_log_rows(db, event=None):
    rows = db.execute("SELECT * FROM app_logs").fetchall()
    out = [r for r in rows if str(r["body"]).startswith("ai_tool.")]
    if event is not None:
        out = [r for r in out if str(r["body"]) == event]
    return out


def _attrs(row):
    attrs = row["attributes"]
    return attrs if isinstance(attrs, dict) else {}


# ------------------------------------------------------------ migration

def test_migration_0011_file_exists():
    files = sorted((MIGRATIONS_DIR / "versions").glob("*.py"))
    stems = [f.stem for f in files if not f.stem.startswith("__")]
    assert any(s.startswith("0011") for s in stems), (
        "マイグレーション 0011 が web/migrations/versions に"
        f"ありません: {stems}")


def _scratch_columns(db, table):
    return {
        row["column_name"]: row
        for row in db.execute(
            "SELECT column_name, data_type, column_default"
            " FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        ).fetchall()
    }


def test_migration_0011_adds_columns_with_defaults(db):
    conn_cols = _scratch_columns(db, "ai_connections")
    assert "tools_enabled" in conn_cols, (
        f"ai_connections.tools_enabled がありません: "
        f"{sorted(conn_cols)}")
    col = conn_cols["tools_enabled"]
    assert col["data_type"] == "boolean", (
        f"tools_enabled の型が boolean ではありません: "
        f"{col['data_type']}")
    assert col["column_default"] is not None and (
        "false" in str(col["column_default"]).lower()), (
        f"tools_enabled の既定値が false ではありません: "
        f"{col['column_default']!r}")

    consult_cols = _scratch_columns(db, "ai_consultations")
    assert "tool_calls_count" in consult_cols, (
        f"ai_consultations.tool_calls_count がありません: "
        f"{sorted(consult_cols)}")
    col = consult_cols["tool_calls_count"]
    assert col["data_type"] == "integer", (
        f"tool_calls_count の型が integer ではありません: "
        f"{col['data_type']}")
    assert col["column_default"] is not None and (
        "0" in str(col["column_default"])), (
        f"tool_calls_count の既定値が 0 ではありません: "
        f"{col['column_default']!r}")

    # 列を指定せずに挿入した行にも既定値が入ること
    db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model)"
        " VALUES ('既定値接続', %s, NULL, 'model-a')", (ENDPOINT,))
    db.execute(
        "INSERT INTO ai_consultations(code, status)"
        " VALUES (%s, 'succeeded')", (CODE,))
    db.commit()
    row = _stored(
        db, "SELECT tools_enabled FROM ai_connections"
            " WHERE name = '既定値接続'")
    assert row["tools_enabled"] in (False, 0), row
    row = _stored(
        db, "SELECT tool_calls_count FROM ai_consultations"
            " WHERE code = %s", (CODE,))
    assert row["tool_calls_count"] == 0, row


# ------------------------------------------------------------ toggle (API)

def test_create_connection_tools_enabled_defaults_off(ai_client, db):
    r = _create_connection(ai_client)
    assert r.status_code == 201, r.text
    assert r.json().get("tools_enabled") is False, r.json()
    row = _stored(
        db, "SELECT tools_enabled FROM ai_connections WHERE name = %s",
        (CONN_NAME,))
    assert row["tools_enabled"] in (False, 0), row


def test_create_connection_with_tools_enabled_on(ai_client, db):
    r = _create_connection(ai_client, tools_enabled=True)
    assert r.status_code == 201, r.text
    assert r.json().get("tools_enabled") is True, r.json()
    row = _stored(
        db, "SELECT tools_enabled FROM ai_connections WHERE name = %s",
        (CONN_NAME,))
    assert row["tools_enabled"] in (True, 1), row


def test_update_connection_toggles_tools_enabled(ai_client, db):
    created = _create_connection(ai_client, tools_enabled=False).json()
    r = ai_client.put(f"{CONN_URL}/{created['id']}", json={
        "name": CONN_NAME, "endpoint": ENDPOINT,
        "api_key": SECRET_KEY, "model": MODEL, "tools_enabled": True,
    })
    assert r.status_code == 200, r.text
    assert r.json().get("tools_enabled") is True, r.json()

    r = ai_client.put(f"{CONN_URL}/{created['id']}", json={
        "name": CONN_NAME, "endpoint": ENDPOINT,
        "api_key": SECRET_KEY, "model": MODEL, "tools_enabled": False,
    })
    assert r.status_code == 200, r.text
    assert r.json().get("tools_enabled") is False, r.json()
    row = _stored(
        db, "SELECT tools_enabled FROM ai_connections WHERE id = %s",
        (created["id"],))
    assert row["tools_enabled"] in (False, 0), row


def test_update_connection_without_tools_enabled_keeps_existing(
        ai_client, db):
    # 省略項目のある編集で誤って OFF にしないこと（ON の保持）
    created = _create_connection(ai_client, tools_enabled=True).json()
    assert created.get("tools_enabled") is True, created
    r = ai_client.put(f"{CONN_URL}/{created['id']}", json={
        "name": CONN_NAME, "endpoint": ENDPOINT,
        "api_key": SECRET_KEY, "model": MODEL,
    })
    assert r.status_code == 200, r.text
    assert r.json().get("tools_enabled") is True, (
        f"tools_enabled 省略時に既存値 ON が保持されません: {r.json()}")
    fetched = ai_client.get(f"{CONN_URL}/{created['id']}").json()
    assert fetched.get("tools_enabled") is True, fetched

    # OFF の保持も同様
    created_off = _create_connection(
        ai_client, name="OFF接続", tools_enabled=False).json()
    r = ai_client.put(f"{CONN_URL}/{created_off['id']}", json={
        "name": "OFF接続", "endpoint": ENDPOINT,
        "api_key": SECRET_KEY, "model": MODEL,
    })
    assert r.status_code == 200, r.text
    assert r.json().get("tools_enabled") is False, r.json()


def test_tools_enabled_included_in_list_and_get_responses(ai_client, db):
    created = _create_connection(ai_client, tools_enabled=True).json()
    body = ai_client.get(CONN_URL).json()
    items = body if isinstance(body, list) else body.get("items", [])
    assert len(items) == 1
    assert items[0].get("tools_enabled") is True, items[0]
    fetched = ai_client.get(f"{CONN_URL}/{created['id']}").json()
    assert fetched.get("tools_enabled") is True, fetched
    assert SECRET_KEY not in ai_client.get(CONN_URL).text


# ------------------------------------------------------------ settings UI

class _AiConnectionsTableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.headers = []
        self.rows = []
        self._in_table = False
        self._in_thead = False
        self._in_tbody = False
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "table" and attr.get("id") == "ai-connections":
            self._in_table = True
        elif self._in_table and tag == "thead":
            self._in_thead = True
        elif self._in_table and tag == "tbody":
            self._in_tbody = True
        elif self._in_table and self._in_tbody and tag == "tr":
            self._row = []
        elif self._in_table and tag in ("th", "td"):
            self._cell = []

    def handle_endtag(self, tag):
        if tag == "table" and self._in_table:
            self._in_table = False
            self._in_thead = False
            self._in_tbody = False
        elif tag == "thead":
            self._in_thead = False
        elif tag == "tbody":
            self._in_tbody = False
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag in ("th", "td") and self._cell is not None:
            text = "".join(self._cell).strip()
            if self._in_thead and tag == "th":
                self.headers.append(text)
            elif self._row is not None and tag == "td":
                self._row.append(text)
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _settings_page(ai_client):
    r = ai_client.get("/settings?tab=ai")
    assert r.status_code == 200, r.text
    return r.text


def test_settings_dialog_has_tools_enabled_checkbox(ai_client, db):
    page = _settings_page(ai_client)
    m = re.search(
        r'<form[^>]*id="ai-conn-form"[^>]*>(.*?)</form>', page, re.S)
    assert m, "設定画面に接続ダイアログ（ai-conn-form）がありません"
    form = m.group(1)
    checkbox = re.search(
        r'<input[^>]*type="checkbox"[^>]*name="tools_enabled"[^>]*>'
        r'|<input[^>]*name="tools_enabled"[^>]*type="checkbox"[^>]*>',
        form)
    assert checkbox, (
        "接続ダイアログ内に name=\"tools_enabled\" のチェックボックス"
        f"がありません: {form[:500]}")
    form_text = re.sub(r"<[^>]+>", " ", form)
    assert "Webの情報を参照する" in form_text, (
        "ダイアログに「Webの情報を参照する」ラベルがありません")
    assert "有効にすると、AIがWebの情報を参照して回答します" in form_text, (
        "ダイアログに新しい hint 文言がありません")
    assert "ツールを使う" not in form_text, (
        "ダイアログに旧ラベル「ツールを使う」が残っています")
    assert "有効にすると、AI相談でモデルがWeb検索とページ取得のツールを使えます" not in form_text, (
        "ダイアログに旧 hint 文言が残っています")


def test_settings_edit_button_carries_tools_enabled_value(ai_client, db):
    on = _create_connection(ai_client, tools_enabled=True)
    assert on.status_code == 201, on.text
    off = _create_connection(
        ai_client, name="OFF接続", tools_enabled=False)
    assert off.status_code == 201, off.text
    page = _settings_page(ai_client)

    def button_tag(conn_id):
        m = re.search(
            rf'<button[^>]*data-ai-conn-edit="{conn_id}"[^>]*>', page)
        assert m, f"編集ボタン（id={conn_id}）が見つかりません"
        return m.group(0)

    def tools_attr(tag):
        m = re.search(r'data-[a-z0-9-]*tools[a-z0-9-]*="([^"]*)"', tag)
        assert m, (
            "編集ボタンの data 属性に tools_enabled の現在値が"
            f"載っていません: {tag}")
        return m.group(1).lower()

    assert tools_attr(button_tag(on.json()["id"])) in (
        "true", "1", "checked", "on"), button_tag(on.json()["id"])
    assert tools_attr(button_tag(off.json()["id"])) in (
        "false", "0", ""), button_tag(off.json()["id"])
    # ダイアログを開いたときに現在値がチェックボックスへ反映される
    # 配線（tools_enabled を読み、checked に反映する）がページにある
    assert "tools_enabled" in page
    assert re.search(r"tools_enabled[\s\S]{0,300}?\.checked"
                     r"|\.checked[\s\S]{0,300}?tools_enabled", page), (
        "編集時に tools_enabled の現在値をダイアログへ反映する"
        "配線がページにありません")


def test_settings_connections_table_columns_unchanged(ai_client, db):
    created = _create_connection(ai_client, tools_enabled=True)
    assert created.status_code == 201, created.text
    parser = _AiConnectionsTableParser()
    parser.feed(_settings_page(ai_client))
    assert parser.headers == [
        "接続名", "エンドポイント", "APIキー", "使用モデル",
        "タイムアウト（秒）", "",
    ], (
        "一覧表に列を追加しない契約（#375 の列構成維持）に反します: "
        f"{parser.headers!r}")


# ------------------------------------------------------------ execution OFF

def test_execution_without_tools_sends_no_tools_and_succeeds(
        ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=False)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert tool_env.chat.calls, "chat completions が呼ばれていません"
    for payload in tool_env.chat.calls:
        assert not payload.get("tools"), (
            f"OFF時は tools を送らないはずです: {payload!r}")
    assert done.get("tool_calls_count") == 0, done
    assert FakeDDGS.calls == []
    assert tool_env.web.calls == []


# ------------------------------------------------------------ execution ON

def test_execution_with_tools_sends_openai_tool_definitions(
        ai_client, db, tool_env):
    _require_ai_tools()
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    first = tool_env.chat.calls[0]
    tools = first.get("tools")
    assert tools, f"ON時は tools を送るはずです: {first!r}"
    by_name = {}
    for entry in tools:
        func = entry.get("function") or {}
        by_name[func.get("name")] = (entry, func)
    assert set(by_name) == {
        "web_search", "web_fetch", "read_result", "calculate",
        "get_jgb_10y_yield", "get_edinet_financial_series",
        "search_edinet_documents", "get_edinet_document"}, by_name
    for name, (entry, func) in by_name.items():
        assert entry.get("type") == "function", entry
        params = func.get("parameters") or {}
        props = params.get("properties") or {}
        if name == "web_search":
            assert "query" in props, func
        elif name == "read_result":
            assert "result_id" in props, func
        elif name == "calculate":
            assert "expression" in props, func
        elif name == "get_edinet_financial_series":
            assert "stock_code" in props, func
        elif name == "get_jgb_10y_yield":
            assert not props, func
        elif name == "search_edinet_documents":
            assert "stock_code" in props and "query" in props, func
        elif name == "get_edinet_document":
            assert "stock_code" in props and "doc_id" in props, func
        else:
            assert "url" in props, func


def test_web_search_roundtrip_succeeds_and_counts(
        ai_client, db, tool_env):
    _require_ai_tools()
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY})
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert "調査完了" in str(done.get("answer") or "")

    assert len(FakeDDGS.calls) == 1, FakeDDGS.calls
    assert FakeDDGS.calls[0]["query"] == QUERY

    contents = _all_tool_contents(tool_env.chat)
    assert contents, "2回目の送信に tool ロールの結果がありません"
    joined = "\n".join(contents)
    assert SEARCH_TITLE in joined, joined
    assert RESULT_URL in joined, joined
    assert SNIPPET_MARKER in joined, joined

    assert done.get("tool_calls_count") == 1, done
    row = _stored(
        db, "SELECT tool_calls_count FROM ai_consultations"
            " WHERE id = %s", (cid,))
    assert row["tool_calls_count"] == 1, row

    rows = _tool_log_rows(db, "ai_tool.web_search")
    assert rows, "ai_tool.web_search のログイベントがありません"
    attrs = _attrs(rows[0])
    assert attrs.get("consultation_id") == cid, attrs
    assert attrs.get("query") == QUERY, attrs
    assert attrs.get("success") in (True, "true"), attrs
    dump = json.dumps(
        [{"body": r["body"], "attributes": r["attributes"]}
         for r in db.execute("SELECT * FROM app_logs").fetchall()],
        ensure_ascii=False, default=str)
    assert SNIPPET_MARKER not in dump, "スニペット本文がログに含まれます"
    assert SEARCH_TITLE not in dump


def test_web_search_results_capped_at_eight(ai_client, db, tool_env):
    _require_ai_tools()
    FakeDDGS.results = _default_search_results(count=10)
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY})
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    joined = "\n".join(_all_tool_contents(tool_env.chat))
    found = re.findall(r"result\.example\.test/page(\d+)", joined)
    assert len(found) <= 8, f"検索結果が8件を超えています: {found}"
    assert "page9" not in joined and "page10" not in joined, joined


def test_web_fetch_extracts_text_into_tool_result(
        ai_client, db, tool_env):
    _require_ai_tools()
    tool_env.chat.responder = _tool_once_then_answer(
        "web_fetch", {"url": PUBLIC_URL})
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert tool_env.web.calls == [PUBLIC_URL], tool_env.web.calls
    contents = _all_tool_contents(tool_env.chat)
    assert contents, "tool ロールの結果がありません"
    joined = "\n".join(contents)
    assert FETCH_MARKER in joined, joined
    assert "<article" not in joined and "<html" not in joined, (
        "本文抽出されず HTML がそのまま返っています")
    assert done.get("tool_calls_count") == 1, done

    rows = _tool_log_rows(db, "ai_tool.web_fetch")
    assert rows, "ai_tool.web_fetch のログイベントがありません"
    attrs = _attrs(rows[0])
    assert attrs.get("consultation_id") == cid, attrs
    assert attrs.get("url") == PUBLIC_URL, attrs
    assert attrs.get("success") in (True, "true"), attrs
    dump = json.dumps(
        [{"body": r["body"], "attributes": r["attributes"]}
         for r in rows], ensure_ascii=False, default=str)
    assert FETCH_MARKER not in dump, "取得本文がログに含まれます"


def test_web_fetch_truncates_over_20000_chars_with_note(
        ai_client, db, tool_env):
    _require_ai_tools()
    tool_env.chat.responder = _tool_once_then_answer(
        "web_fetch", {"url": LONG_URL})
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    contents = _all_tool_contents(tool_env.chat)
    assert contents, "tool ロールの結果がありません"
    joined = "\n".join(contents)
    assert "段落番号0" in joined, joined[:500]
    assert "段落番号219" not in joined, "末尾まで含まれており切断されていません"
    assert len(joined) <= 22000, (
        f"ツール結果が20,000字+注記の範囲を超えています: {len(joined)}")
    assert re.search(r"切り取|省略|途中まで|truncat|20,?000", joined), (
        "切断した旨が結果に明記されていません")


# ------------------------------------------------------------ SSRF

def _fetch_rejected(ai_client, db, tool_env, url):
    tool_env.chat.responder = _tool_once_then_answer(
        "web_fetch", {"url": url})
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    # 拒否はツール結果としてモデルに返り、相談自体は継続できる
    assert done.get("status") in SUCCEEDED, done
    contents = _all_tool_contents(tool_env.chat)
    assert contents, "tool ロールの結果がありません"
    joined = "\n".join(contents)
    assert REJECT_RE.search(joined), (
        f"拒否理由つきのツール結果になっていません: {joined[:500]}")
    rows = _tool_log_rows(db, "ai_tool.web_fetch")
    assert rows, "ai_tool.web_fetch のログイベントがありません"
    attrs = _attrs(rows[0])
    assert attrs.get("success") in (False, "false"), attrs
    assert attrs.get("reason"), f"失敗理由がログにありません: {attrs}"
    return cid, done


def test_ssrf_rejects_host_resolving_to_private_ip(
        ai_client, db, tool_env):
    _require_ai_tools()
    _fetch_rejected(ai_client, db, tool_env, PRIVATE_URL)
    assert tool_env.web.calls == [], (
        f"プライベートIPへ解決されるURLで取得が呼ばれました: "
        f"{tool_env.web.calls}")


def test_ssrf_rejects_private_ip_literal_url(ai_client, db, tool_env):
    _require_ai_tools()
    _fetch_rejected(ai_client, db, tool_env, PRIVATE_IP_URL)
    assert tool_env.web.calls == [], (
        f"プライベートIPリテラルで取得が呼ばれました: "
        f"{tool_env.web.calls}")


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://public.example.test/file",
    "gopher://public.example.test/",
])
def test_ssrf_rejects_non_http_schemes(ai_client, db, tool_env, url):
    _require_ai_tools()
    _fetch_rejected(ai_client, db, tool_env, url)
    assert tool_env.web.calls == [], (
        f"http/https 以外のスキームで取得が呼ばれました: "
        f"{tool_env.web.calls}")


def test_ssrf_rejects_redirect_to_private_ip(ai_client, db, tool_env):
    _require_ai_tools()
    _fetch_rejected(ai_client, db, tool_env, REDIRECT_URL)
    assert tool_env.web.calls, "リダイレクト元の取得がありません"
    assert all(PRIVATE_HOST not in u for u in tool_env.web.calls), (
        f"リダイレクト先のプライベートIPへ取得が届きました: "
        f"{tool_env.web.calls}")


# ------------------------------------------------------------ loop limit

def test_tool_loop_stops_at_ten_and_generates_final_answer(
        ai_client, db, tool_env):
    _require_ai_tools()
    tool_env.chat.responder = _always_tool(
        "web_search", {"query": QUERY})
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert len(FakeDDGS.calls) == 10, (
        f"ツール実行は10回で止まるはずです: {len(FakeDDGS.calls)}")
    assert done.get("tool_calls_count") == 10, done
    assert len(tool_env.chat.calls) == 11, (
        f"ツール往復10回＋最終生成1回のはずです: "
        f"{len(tool_env.chat.calls)}")
    final_names = [
        (t.get("function") or {}).get("name")
        for t in tool_env.chat.calls[-1].get("tools") or []]
    assert final_names == ["calculate"], (
        f"最終生成では calculate のみで送るはずです（#406）: "
        f"{final_names}")


def test_tool_loop_final_generation_failure_fails_consultation(
        ai_client, db, tool_env):
    _require_ai_tools()

    def responder(n, payload):
        messages = (payload or {}).get("messages") or []
        has_tool = any(isinstance(m, dict) and m.get("role") == "tool"
                       for m in messages)
        tools = (payload or {}).get("tools")
        names = {(t.get("function") or {}).get("name")
                 for t in tools or []}
        if has_tool and (not tools or names == {"calculate"}):
            return _ChatResponse(500, {
                "error": {"message": "final generation exploded"}})
        return _tool_payload("web_search", {"query": QUERY},
                             call_id=f"call_{n}")

    tool_env.chat.responder = responder
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in FAILED, (
        f"最終生成も失敗したら相談は失敗のはずです: {done!r}")
    assert len(FakeDDGS.calls) == 10, len(FakeDDGS.calls)
    assert done.get("tool_calls_count") == 10, done


# ------------------------------------------------------------ compatibility / failures

def test_tools_on_but_no_tool_calls_is_single_shot(
        ai_client, db, tool_env):
    _require_ai_tools()
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert len(tool_env.chat.calls) == 1, tool_env.chat.calls
    assert done.get("tool_calls_count") == 0, done
    assert FakeDDGS.calls == []


def test_tool_failure_returns_error_to_model_and_continues(
        ai_client, db, tool_env):
    _require_ai_tools()
    FakeDDGS.error = RuntimeError("ddgs exploded marker")
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY})
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    _cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, (
        f"ツール失敗でも相談は継続できるはずです: {done!r}")
    contents = _all_tool_contents(tool_env.chat)
    assert contents, "tool ロールの結果がありません"
    joined = "\n".join(contents)
    assert re.search(r"ddgs exploded|失敗|エラー|error|failed",
                     joined, re.I), (
        f"ツール失敗がモデルへ返っていません: {joined[:500]}")
    rows = _tool_log_rows(db, "ai_tool.web_search")
    assert rows, "ai_tool.web_search のログイベントがありません"
    attrs = _attrs(rows[0])
    assert attrs.get("success") in (False, "false"), attrs
    assert attrs.get("reason"), f"失敗理由がログにありません: {attrs}"


def test_consultation_page_shows_tool_calls_count_only(
        ai_client, db, tool_env):
    _require_ai_tools()
    seed_settings(db)
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY})
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    r = ai_client.get(f"/consultations/{cid}")
    assert r.status_code == 200, r.status_code
    text = re.sub(r"<[^>]+>", " ", r.text)
    idx = text.find("Web参照回数")
    assert idx >= 0, "相談ページに「Web参照回数」が表示されません"
    assert "ツール実行回数" not in text, (
        "相談ページに旧ラベル「ツール実行回数」が残っています")
    around = text[idx:idx + 60]
    assert re.search(r"(?<!\d)1(?!\d)", around), (
        f"Web参照回数の近くに回数 1 が表示されません: {around!r}")
    # 回数のみ表示: 検索クエリやスニペット等のツール内容は出さない
    assert QUERY not in r.text
    assert SNIPPET_MARKER not in r.text
