"""Issue #395: web_fetch 結果の外部保存と read_result ツール。

仕様（Issue #395 本文と、テスト作成時に固定した命名契約）:
1. web_fetch が本文を取得したら、本文を DB の新テーブル
   ``ai_tool_results`` に保存し（相談レコードに紐づけ、相談の
   削除時に一緒に削除される）、モデルには本文の代わりに
   参照カードだけを返す。カードには少なくとも次を含める:
   結果ID（``result_id`` の値として読み取れる形）、URL、
   タイトル（取得できれば）、本文の文字数、冒頭のプレビュー
   （400〜600字程度）。プレビュー範囲を超えた本文はカードに
   含めない。
2. 新ツール ``read_result`` を追加する。引数は ``result_id``
   （整数）と ``offset``（読み取り開始位置、0始まり）。
   1回あたり最大4,000字程度を返し、続きがある場合は次の
   読み取り位置（offset）が分かる形で示し、最終チャンクでは
   続きが無い（終了）ことが分かる形にする。読み取りの累積
   予算は設けない。
3. ツールが有効な接続（tools_enabled = ON）でのみこの仕組みが
   働く。OFF時は tools 自体が送られず、プロンプト（system）は
   従来の ``BASE_INSTRUCTION`` とバイト単位で同一である。
   ON時はベース指示にカードの使い方（保存された結果は
   read_result で読むこと等）が含まれる。
4. ログ: ``ai_tool.web_fetch`` の成功イベントに ``result_id``
   を含める。``ai_tool.read_result`` イベントを相談ID
   （consultation_id）・結果ID（result_id）・読み取り位置
   （offset）・文字数（result_chars）・成否（success）つきで
   記録する。本文の内容はログに含めない。
5. web_search の結果は従来どおり直接返し、カード化しない
   （ai_tool_results にも保存しない）。
6. 相談を API で削除すると、保存された結果行も消える。
7. マイグレーション 0012（down_revision =
   ``0011_ai_builtin_tools``）で ``ai_tool_results`` テーブルを
   追加する。テーブルは少なくとも consultation_id、url、
   本文を保持するテキスト列を持つ。
8. read_result に存在しないID／他の相談の結果IDを渡した場合は
   例外ではなくエラー文字列がモデルへ返り、相談は落ちない。
   成功した相談では tool_calls_count に web_fetch と
   read_result の実行が数えられる。

フェイク境界（契約）: ツールの実装置き場所は
``web/app/core/ai_tools.py`` とし、``app.core.ai_tools`` の
``DDGS`` / ``httpx`` / 名前解決（``socket.getaddrinfo`` 相当）を
monkeypatch で差し替える。chat completions 側は既存テスト
（test_ai_builtin_tools_379.py）の流儀で httpx を差し替える。
実ネットワーク・実時刻には依存しない。

Red の確認（想定）: 現行コードには ai_tool_results テーブルも
0012 マイグレーションも read_result ツールもカード返却も無い
ため、各テストはテーブル・ファイル・ツールの不在、カードでは
なく本文が直接返ること、プロンプトにカード利用の指示が無い
ことで失敗する想定。セットアップ由来のエラー（DB 接続等）では
失敗しないこと。
"""

import ipaddress
import json
import re
import socket
import time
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
SECRET_KEY = "test-only-tool-results-key-395"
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

STORY_HOST = "story.example.test"
STORY_URL = f"https://{STORY_HOST}/story"
STORY_TITLE = "物語記事タイトルマーカー"
HEAD_MARKER = "冒頭マーカー先頭の事実"
TAIL_MARKER = "後方マーカー末尾の事実"

SUCCEEDED = {"succeeded", "success", "completed", "done", "complete",
             "ok", "完了", "成功"}
FAILED = {"failed", "failure", "error", "失敗", "エラー"}

ERROR_RE = re.compile(r"エラー|error|失敗|見つかりません|存在しません|"
                      r"権限|許可|not found|invalid", re.I)
END_RE = re.compile(r"続きはありません|続きなし|これで終了|最終チャンク|"
                    r"終了です|\(end\)|\bEND\b", re.I)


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


def _tool_messages(payload):
    messages = (payload or {}).get("messages") or []
    return [m for m in messages
            if isinstance(m, dict) and m.get("role") == "tool"]


def _tool_contents(payload):
    contents = []
    for msg in _tool_messages(payload):
        content = msg.get("content")
        if isinstance(content, list):
            content = " ".join(
                str(c.get("text", c)) if isinstance(c, dict)
                else str(c) for c in content)
        contents.append(str(content))
    return contents


def _all_tool_contents(chat):
    contents = []
    for payload in chat.calls:
        contents.extend(_tool_contents(payload))
    return contents


def _tool_once_then_answer(name, arguments, answer=FINAL_ANSWER):
    def responder(n, payload):
        if _tool_contents(payload):
            return _answer_payload(answer)
        return _tool_payload(name, arguments)
    return responder


# ------------------------------------------------------------ card parsing

def _parse_result_id(text):
    """カード／結果文字列から結果IDを取り出す（契約上の表記ゆれ許容）。"""
    for pattern in (
            r"result[_ ]?id\D{0,4}(\d+)",
            r"結果\s*ID\D{0,4}(\d+)",
            r"結果ID\D{0,4}(\d+)",
            r"\bID\D{0,4}(\d+)"):
        m = re.search(pattern, text, re.I)
        if m:
            return int(m.group(1))
    return None


def _parse_next_offset(text):
    """続きの読み取り位置を取り出す。取れなければ None。"""
    for pattern in (
            r"next[_ ]?offset\D{0,4}(\d+)",
            r"次の(?:読み取り)?位置\D{0,4}(\d+)",
            r"続き\D{0,30}?(\d{2,})\s*(?:字目|文字目|から)"):
        m = re.search(pattern, text, re.I)
        if m:
            return int(m.group(1))
    if "続き" in text:
        m = re.search(r"(\d{2,})\s*[〜～\-–]\s*(\d{2,})\s*字", text)
        if m:
            return int(m.group(2))
        m = re.search(r"offset\D{0,4}(\d+)", text, re.I)
        if m:
            return int(m.group(1))
    return None


def _fetch_then_page_to_tail(state):
    """web_fetch → カード → read_result を続きが尽きるまで繰り返す応答。

    state に seen（読んだチャンク列）と result_id を残す。
    """
    def responder(n, payload):
        contents = _tool_contents(payload)
        if not contents:
            return _tool_payload("web_fetch", {"url": STORY_URL},
                                 call_id=f"call_{n}")
        last = contents[-1]
        state.setdefault("seen", []).append(last)
        if TAIL_MARKER in last:
            return _answer_payload()
        result_id = _parse_result_id(last)
        if result_id is None:
            result_id = state.get("result_id")
        else:
            state["result_id"] = result_id
        if result_id is None:
            return _answer_payload()
        next_offset = _parse_next_offset(last)
        if next_offset is None:
            # カード（初回）は offset 0 から読む
            next_offset = 0 if len(contents) == 1 else None
        if next_offset is None:
            return _answer_payload()
        return _tool_payload(
            "read_result",
            {"result_id": result_id, "offset": next_offset},
            call_id=f"call_{n}")
    return responder


# ------------------------------------------------------------ fake web

def _story_html():
    paras = []
    for i in range(120):
        prefix = ""
        if i == 0:
            prefix = f"{HEAD_MARKER}。"
        if i == 100:
            prefix = f"{TAIL_MARKER}。"
        paras.append(
            f"<p>{prefix}段落番号{i}番目の本文です。市場の動向、"
            "企業の業績、配当政策、株主優待の内容など、多角的な"
            "観点から検討を重ねることが長期投資では欠かせません。"
            "加えて金利や為替の変動も評価に影響するため注意が"
            "必要です。</p>"
        )
    return (
        f"<html><head><title>{STORY_TITLE}</title></head><body>"
        f"<article><h1>{STORY_TITLE}</h1>"
        + "".join(paras) + "</article></body></html>"
    )


class FakeWeb:
    """web_fetch 用 HTTP のフェイク。取得した URL を記録する。"""

    def __init__(self):
        self.calls = []
        self.pages = {STORY_HOST: _story_html()}

    def handle(self, method, url):
        self.calls.append(url)
        host = urlparse(url).hostname or ""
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
    STORY_HOST: "93.184.216.34",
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
    """client を作ってから httpx / DNS / DDGS をフェイクに差し替える。"""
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
    seed_settings(db)
    seed_stock_holding(db)
    conn = _create_connection(ai_client, **conn_overrides)
    assert conn.status_code == 201, conn.text
    skill = _create_skill(ai_client)
    return conn.json()["id"], skill["id"]


def _table_exists(db, table):
    row = db.execute(
        "SELECT 1 FROM information_schema.tables"
        " WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchone()
    return row is not None


def _result_rows(db, consultation_id=None):
    """ai_tool_results の行を返す。テーブル不在は仕様未実装として失敗。"""
    assert _table_exists(db, "ai_tool_results"), (
        "ai_tool_results テーブルがありません"
        "（web_fetch 結果の保存先テーブル）")
    if consultation_id is None:
        return db.execute(
            "SELECT * FROM ai_tool_results ORDER BY id").fetchall()
    return db.execute(
        "SELECT * FROM ai_tool_results WHERE consultation_id = %s"
        " ORDER BY id", (consultation_id,),
    ).fetchall()


def _row_text(row):
    return "\n".join(str(v) for v in dict(row).values()
                     if isinstance(v, str))


def _tool_log_rows(db, event=None):
    rows = db.execute("SELECT * FROM app_logs").fetchall()
    out = [r for r in rows if str(r["body"]).startswith("ai_tool.")]
    if event is not None:
        out = [r for r in out if str(r["body"]) == event]
    return out


def _attrs(row):
    attrs = row["attributes"]
    return attrs if isinstance(attrs, dict) else {}


def _system_content(chat):
    assert chat.calls, "chat API が呼ばれていません"
    messages = chat.calls[0].get("messages") or []
    systems = [m.get("content") for m in messages
               if isinstance(m, dict) and m.get("role") == "system"]
    assert systems, "system メッセージがありません"
    return systems[0]


def _tool_definition_names(chat):
    assert chat.calls, "chat API が呼ばれていません"
    tools = chat.calls[0].get("tools") or []
    names = []
    for tool in tools:
        func = tool.get("function") or {}
        if func.get("name"):
            names.append(func["name"])
    return names


# ------------------------------------------------------------ migration

def test_migration_0012_creates_ai_tool_results_table(db):
    files = sorted((MIGRATIONS_DIR / "versions").glob("*.py"))
    stems = [f.stem for f in files if not f.stem.startswith("__")]
    matched = [f for f in files if f.stem.startswith("0012")]
    assert matched, (
        "マイグレーション 0012 が web/migrations/versions に"
        f"ありません: {stems}")
    text = matched[0].read_text(encoding="utf-8")
    assert "0011_ai_builtin_tools" in text, (
        "0012 の down_revision が 0011_ai_builtin_tools ではありません")
    assert "ai_tool_results" in text, (
        "0012 が ai_tool_results テーブルを作成していません")

    # conftest のセッションフィクスチャが upgrade head 済みのはず
    assert _table_exists(db, "ai_tool_results"), (
        "upgrade 後に ai_tool_results テーブルが存在しません")
    cols = {
        row["column_name"]
        for row in db.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public'"
            " AND table_name = 'ai_tool_results'"
        ).fetchall()
    }
    assert "consultation_id" in cols, (
        f"ai_tool_results に consultation_id がありません: {cols}")
    assert "url" in cols, (
        f"ai_tool_results に url がありません: {cols}")
    assert cols & {"content", "body", "text", "full_text"}, (
        f"ai_tool_results に本文を保持する列がありません: {cols}")


# ------------------------------------------------------------ card

def test_fetch_returns_card_not_full_body(ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    tool_env.chat.responder = _tool_once_then_answer(
        "web_fetch", {"url": STORY_URL})
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done

    contents = _all_tool_contents(tool_env.chat)
    assert contents, "tool ロールの結果がありません"
    card = contents[-1]

    # カードであること: 本文全体ではなく参照情報だけが返る
    result_id = _parse_result_id(card)
    assert result_id is not None, (
        f"カードに結果IDが読み取れる形で含まれていません: {card[:400]}")
    assert STORY_URL in card, f"カードにURLが含まれていません: {card[:400]}"
    assert STORY_TITLE in card, (
        f"カードにタイトルが含まれていません: {card[:400]}")
    numbers = [int(n) for n in re.findall(r"\d+", card)]
    assert numbers and max(numbers) >= 5000, (
        f"カードに本文の文字数（全体）が含まれていません: {card[:400]}")
    # プレビュー: 冒頭は含むが、プレビュー範囲を超えた本文は含まない
    assert HEAD_MARKER in card, (
        f"カードに冒頭プレビューが含まれていません: {card[:400]}")
    assert TAIL_MARKER not in card, (
        "カードにプレビュー範囲を超えた本文が含まれています")
    assert len(card) <= 1500, (
        f"カードが大きすぎます（本文が直接返っている疑い）: {len(card)}字")

    # 本文は DB に保存されていること
    rows = _result_rows(db, cid)
    assert rows, "web_fetch の結果が ai_tool_results に保存されていません"
    saved = "\n".join(_row_text(r) for r in rows)
    assert TAIL_MARKER in saved, (
        "保存された結果に本文の後方部分が含まれていません")
    assert any(int(r["id"]) == result_id for r in rows), (
        "カードの結果IDと保存行のIDが一致しません")


def test_read_result_tool_is_offered_when_tools_enabled(
        ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    names = _tool_definition_names(tool_env.chat)
    assert "read_result" in names, (
        f"ON接続で read_result ツールが提供されていません: {names}")
    assert "web_fetch" in names and "web_search" in names, names
    # read_result の引数に result_id と offset（読み取り位置）があること
    tools = tool_env.chat.calls[0].get("tools") or []
    read_def = next(
        t for t in tools
        if (t.get("function") or {}).get("name") == "read_result")
    props = ((read_def["function"].get("parameters") or {})
             .get("properties") or {})
    assert "result_id" in props, (
        f"read_result に result_id 引数がありません: {props}")
    assert props.keys() & {"offset", "position", "start"}, (
        f"read_result に読み取り位置の引数がありません: {props}")


# ------------------------------------------------------------ paging

def test_read_result_paging_reaches_tail_and_counts_calls(
        ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    state = {}
    tool_env.chat.responder = _fetch_then_page_to_tail(state)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done

    seen = state.get("seen") or []
    assert len(seen) >= 3, (
        f"カード＋複数チャンクの読み取りが行われていません: {len(seen)}件")
    chunks = seen[1:]
    assert any(TAIL_MARKER in c for c in chunks), (
        "read_result で本文の後方マーカーまで到達できていません")
    for chunk in chunks:
        assert len(chunk) <= 4600, (
            f"read_result の1回分が大きすぎます: {len(chunk)}字")
    # 続きがあるチャンクには次の位置が示され、最終チャンクでは
    # 終了が分かること
    for chunk in chunks[:-1]:
        assert _parse_next_offset(chunk) is not None, (
            f"続きがあるのに次の読み取り位置が示されていません: "
            f"{chunk[:300]}")
    assert END_RE.search(chunks[-1]), (
        f"最終チャンクで読み取り終了が分かりません: {chunks[-1][:300]}")

    # tool_calls_count に fetch と read が数えられること
    count = done.get("tool_calls_count")
    assert isinstance(count, int) and count >= 1 + len(chunks), (
        f"tool_calls_count に fetch と read_result が数えられていません: "
        f"{count!r}（fetch 1 + read {len(chunks)} 以上のはず）")


# ------------------------------------------------------------ read errors

def test_read_result_unknown_id_returns_error_string(
        ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    tool_env.chat.responder = _tool_once_then_answer(
        "read_result", {"result_id": 999999, "offset": 0})
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, (
        f"存在しないIDでも相談は落ちないはずです: {done!r}")
    contents = _all_tool_contents(tool_env.chat)
    assert contents, "tool ロールの結果がありません"
    assert ERROR_RE.search(contents[-1]), (
        f"存在しないIDへの read_result がエラー文字列になっていません: "
        f"{contents[-1][:300]}")
    assert TAIL_MARKER not in contents[-1]


def test_read_result_other_consultation_id_returns_error_string(
        ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    # 1件目: web_fetch で結果を保存する
    tool_env.chat.responder = _tool_once_then_answer(
        "web_fetch", {"url": STORY_URL})
    cid1, done1 = _start_and_wait(ai_client, conn_id, skill_id)
    assert done1.get("status") in SUCCEEDED, done1
    rows = _result_rows(db, cid1)
    assert rows, "1件目の相談で結果が保存されていません"
    stolen_id = int(rows[0]["id"])

    # 2件目: 他の相談の結果IDを読もうとする
    tool_env.chat.calls.clear()
    tool_env.chat.responder = _tool_once_then_answer(
        "read_result", {"result_id": stolen_id, "offset": 0})
    cid2, done2 = _start_and_wait(ai_client, conn_id, skill_id)
    assert cid2 != cid1
    assert done2.get("status") in SUCCEEDED, (
        f"他相談のIDでも相談は落ちないはずです: {done2!r}")
    contents = _all_tool_contents(tool_env.chat)
    assert contents, "tool ロールの結果がありません"
    assert ERROR_RE.search(contents[-1]), (
        f"他相談の結果への read_result がエラー文字列になっていません: "
        f"{contents[-1][:300]}")
    assert TAIL_MARKER not in contents[-1], (
        "他の相談の結果本文が返ってしまっています")


# ------------------------------------------------------------ prompt / OFF

def test_off_connection_sends_no_tools_and_prompt_unchanged(
        ai_client, db, tool_env):
    from app.core.ai_consultation import BASE_INSTRUCTION

    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=False)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert tool_env.chat.calls, "chat API が呼ばれていません"
    payload = tool_env.chat.calls[0]
    assert not payload.get("tools"), (
        f"OFF接続で tools が送られています: {payload.get('tools')}")
    assert _system_content(tool_env.chat) == BASE_INSTRUCTION, (
        "OFF接続のプロンプトが従来の BASE_INSTRUCTION と"
        "バイト単位で一致しません")


def test_on_connection_prompt_includes_card_guidance(
        ai_client, db, tool_env):
    from app.core.ai_consultation import BASE_INSTRUCTION

    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    system = _system_content(tool_env.chat)
    assert system != BASE_INSTRUCTION, (
        "ON接続のプロンプトにカード利用の指示が追加されていません")
    assert "read_result" in system, (
        f"ON接続のプロンプトに read_result への言及がありません: "
        f"{system[:400]}")
    assert "カード" in system or "保存" in system, (
        f"ON接続のプロンプトにカード／保存の説明がありません: "
        f"{system[:400]}")


# ------------------------------------------------------------ deletion

def test_delete_consultation_removes_saved_results(
        ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    tool_env.chat.responder = _tool_once_then_answer(
        "web_fetch", {"url": STORY_URL})
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    assert _result_rows(db, cid), "削除前に保存結果がありません"

    r = ai_client.delete(f"{CONSULT_URL}/{cid}")
    assert r.status_code in (200, 204), r.text
    assert ai_client.get(f"{CONSULT_URL}/{cid}").status_code == 404
    assert _result_rows(db, cid) == [], (
        "相談を削除しても保存結果が残っています")


# ------------------------------------------------------------ logs

def test_tool_logs_include_result_id_and_read_result_event(
        ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    state = {}
    tool_env.chat.responder = _fetch_then_page_to_tail(state)
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    result_id = state.get("result_id")
    assert result_id is not None

    fetch_rows = [r for r in _tool_log_rows(db, "ai_tool.web_fetch")
                  if _attrs(r).get("success") in (True, "true")]
    assert fetch_rows, "ai_tool.web_fetch の成功ログがありません"
    fetch_attrs = _attrs(fetch_rows[0])
    assert fetch_attrs.get("result_id") is not None, (
        f"web_fetch ログに result_id が含まれていません: {fetch_attrs}")
    assert int(fetch_attrs["result_id"]) == result_id, fetch_attrs

    read_rows = _tool_log_rows(db, "ai_tool.read_result")
    assert read_rows, "ai_tool.read_result のログイベントがありません"
    ok_rows = [r for r in read_rows
               if _attrs(r).get("success") in (True, "true")]
    assert ok_rows, f"read_result の成功ログがありません: {read_rows}"
    attrs = _attrs(ok_rows[0])
    assert int(attrs.get("consultation_id") or 0) == cid, attrs
    assert int(attrs.get("result_id") or 0) == result_id, attrs
    assert ("offset" in attrs) or ("position" in attrs), (
        f"read_result ログに読み取り位置がありません: {attrs}")
    chars = attrs.get("result_chars", attrs.get("chars"))
    assert chars is not None and int(chars) > 0, (
        f"read_result ログに文字数がありません: {attrs}")
    # ログに本文の内容は含めない
    for row in fetch_rows + read_rows:
        assert TAIL_MARKER not in str(row["body"])
        assert TAIL_MARKER not in json.dumps(_attrs(row),
                                             ensure_ascii=False)


# ------------------------------------------------------------ web_search

def test_web_search_results_are_not_cardified(ai_client, db, tool_env):
    conn_id, skill_id = _setup_consult(ai_client, db,
                                       tools_enabled=True)
    tool_env.chat.responder = _tool_once_then_answer(
        "web_search", {"query": QUERY})
    cid, done = _start_and_wait(ai_client, conn_id, skill_id)
    assert done.get("status") in SUCCEEDED, done
    contents = _all_tool_contents(tool_env.chat)
    assert contents, "tool ロールの結果がありません"
    joined = "\n".join(contents)
    assert SNIPPET_MARKER in joined, (
        "web_search の結果が従来どおり直接返っていません")
    assert _parse_result_id(joined) is None or SNIPPET_MARKER in joined
    if _table_exists(db, "ai_tool_results"):
        assert _result_rows(db, cid) == [], (
            "web_search の結果が ai_tool_results に保存されています")
