"""Issue #412: AI相談の web_fetch で PDF をサイドカー変換する。

仕様（Issue #412 本文）:
1. web_fetch で PDF を取得したとき、専用変換コンテナ
   （サイドカー、Python 3.12系 + MarkItDown [pdf] のみ、
   メモリ・CPU上限付き）で Markdown へ変換してから、既存の
   保存・参照カード経路（ai_tool_results、#395）に載せる。
2. PDF判定は Content-Type（application/pdf）または
   URL拡張子（.pdf）を基本とする。
3. サイドカーは取得済みバイト列を受け取って変換だけを行う
   （外部アクセスしない）。URL取得と SSRF 対策は既存アプリ側
   経路で担保する。
4. 変換結果は既存の保存・カード経路にそのまま載せる。
   本文上限（20,000字）など既存ルールは従来どおり。
5. サイドカー失敗・タイムアウト・空結果時は従来経路
   （trafilatura）へフォールバックし、相談を止めない。
   従来経路でも抽出不能なら従来どおりエラー文字列を返す。
6. ログ ai_tool.web_fetch で変換経路（サイドカー／
   フォールバック）が判別できる。
7. ツールOFF時は従来と同一（OFF時はツール自体が送られない
   ため、ここでは扱わない。既存テストが担保する）。
範囲外: HTML変換の MarkItDown 化、PDF以外の形式、
相談をまたぐキャッシュ、スキル改訂。
サイドカー自体（compose 定義・上限・MarkItDown 導入）と
docs 現行化は、ここでは検証しない（実装PR側の確認事項）。

フェイク境界（想定契約。実装担当はこの形に合わせること）:
- 取得そのものは既存の流儀どおり ``app.core.ai_tools.httpx``
  （およびグローバル ``httpx.Client``）と名前解決
  （``ai_tools.getaddrinfo`` / ``socket.getaddrinfo``）を
  monkeypatch で差し替える。実ネットワーク・実時刻に依存しない。
- サイドカー呼び出しは、``app.core.ai_tools`` のモジュール
  グローバル関数 ``_convert_pdf_via_sidecar(content: bytes) -> str``
  を経由すること（DDGS / getaddrinfo と同じ差し替え可能な
  境界）。引数は取得済みバイト列のみ（URLは渡さない。
  サイドカーに外部アクセスさせないため）。戻り値は変換後の
  Markdown 文字列。失敗・タイムアウト時は例外を送出する。
  実装が別モジュールに置く場合も、ai_tools 側でこの名前で
  参照し、呼び出しがこのグローバル名経由になること。
  ここではこの関数を monkeypatch で差し替え、呼び出し
  （回数・受け取ったバイト列）を記録する。
- 保存・照合は実 DB（ai_tool_results）に対して行う。
- ログの変換経路は属性名・属性値を固定せず、サイドカー経由と
  フォールバック経由の記録が互いに判別できること（経路を示す
  語、または経路系の属性名で値が異なること）で確認する。
  #410 の deduped と同じ流儀。

Red の確認（想定）: 現行コードは PDF 判定もサイドカー変換も
しないため、PDF取得時は変換結果（Markdown）が保存されず、
サイドカー呼び出しも記録されず、ログにも経路の判別材料が
無いことで失敗する。非PDF（HTML）の従来経路と SSRF 拒否は、
過剰な変換・対策の退行を防ぐ回帰ガードとして現行でも通る
想定。セットアップ由来のエラー（DB 接続等）では失敗しない
こと。
"""
import ipaddress
import json
import re
import socket
import time
import types

import httpx
import pytest

import app.core.ai_tools as ai_tools

PUBLIC_HOST = "public.example.test"
PRIVATE_HOST = "private.example.test"

# Content-Type で PDF と分かる URL（拡張子は .pdf でない）
PDF_CT_URL = f"https://{PUBLIC_HOST}/report"
# 拡張子 .pdf（クエリ付き）だが Content-Type は PDF でない URL
PDF_EXT_URL = f"https://{PUBLIC_HOST}/report.pdf?download=1"
HTML_URL = f"https://{PUBLIC_HOST}/article"
PRIVATE_PDF_URL = f"https://{PRIVATE_HOST}/secret.pdf"
PRIVATE_IP_PDF_URL = "http://192.168.1.10/secret.pdf"
REDIRECT_PDF_URL = f"https://{PUBLIC_HOST}/go.pdf"

PDF_BYTES = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\n%%EOF\n"

# サイドカー変換結果（表を含む Markdown）のマーカー
SIDECAR_MARKER = "サイドカー変換マーカー決算概要"
SIDECAR_MARKDOWN = (
    f"# {SIDECAR_MARKER}\n\n"
    "変換された本文です。\n\n"
    "| 項目 | 金額 |\n"
    "| --- | ---: |\n"
    "| 売上高 | 1,234 |\n"
    "| 営業利益 | 567 |\n"
)

# フォールバック（従来経路）で抽出できる本文のマーカー。
# サイドカー失敗時に従来経路へ落ちたことを、保存本文で確認する
# ため、PDFとして配信されるが中身は抽出可能なテキストにする。
FALLBACK_MARKER = "フォールバック本文マーカー従来抽出"
FALLBACK_HTML = (
    "<html><head><title>資料タイトル</title></head><body><article>"
    f"<h1>{FALLBACK_MARKER}</h1>"
    + "<p>従来経路で抽出される本文の段落です。市場の動向や業績の"
      "内容を多角的に検討することが重要です。</p>" * 5
    + "</article></body></html>"
)

HTML_MARKER = "通常記事マーカーHTML本文"
HTML_PAGE = (
    "<html><head><title>記事タイトル</title></head><body><article>"
    f"<h1>{HTML_MARKER}</h1>"
    + "<p>通常のHTML記事の本文段落です。市場の動向や業績の内容を"
      "多角的に検討することが重要です。</p>" * 5
    + "</article></body></html>"
)

_SIDECAR_RE = re.compile(
    r"sidecar|markitdown|pdf|サイドカー|変換", re.I)
_FALLBACK_RE = re.compile(
    r"fallback|trafilatura|従来|フォールバック", re.I)
_ROUTE_KEY_RE = re.compile(
    r"sidecar|markitdown|pdf|fallback|conversion|convert|route"
    r"|経路|変換|フォールバック", re.I)


# ------------------------------------------------------------ helpers

def _make_consultation(db):
    row = db.execute(
        "INSERT INTO ai_consultations (code, status)"
        " VALUES ('9999', 'succeeded') RETURNING id").fetchone()
    db.commit()
    return int(row["id"])


def _saved_rows(db, consultation_id):
    return db.execute(
        "SELECT * FROM ai_tool_results WHERE consultation_id = %s"
        " ORDER BY id", (consultation_id,)).fetchall()


def _fetch_tool(url, consultation_id):
    return ai_tools.execute_tool(
        "web_fetch", {"url": url}, consultation_id=consultation_id)


def _parse_result_id(card):
    m = re.search(r"result[_ ]?id\D{0,4}(\d+)", card, re.I)
    return int(m.group(1)) if m else None


def _web_fetch_log_rows(db, consultation_id, count):
    """ai_tool.web_fetch の成功ログを id 順に返す（遅延に少し待つ）。"""
    rows = []
    for _ in range(40):
        rows = [
            r for r in db.execute(
                "SELECT * FROM app_logs ORDER BY id").fetchall()
            if str(r["body"]) == "ai_tool.web_fetch"
            and isinstance(r["attributes"], dict)
            and r["attributes"].get("consultation_id") == consultation_id
            and r["attributes"].get("success") in (True, "true")
        ]
        if len(rows) >= count:
            return rows
        time.sleep(0.05)
    return rows


class FakeWeb:
    """web_fetch 用 HTTP のフェイク。URL ごとに配信内容を切り替える。"""

    def __init__(self):
        self.calls = []
        # url -> (status, content bytes, headers)
        self.routes = {}

    def add(self, url, content, content_type, status=200, headers=None):
        merged = {"Content-Type": content_type}
        merged.update(headers or {})
        if isinstance(content, str):
            content = content.encode("utf-8")
        self.routes[url] = (status, content, merged)

    def handle(self, method, url):
        url = str(url)
        self.calls.append(url)
        if url not in self.routes:
            return httpx.Response(
                404, text="not found",
                request=httpx.Request(method, url))
        status, content, headers = self.routes[url]
        return httpx.Response(
            status, content=content, headers=headers,
            request=httpx.Request(method, url))


class FakeSidecar:
    """_convert_pdf_via_sidecar のフェイク。呼び出しを記録する。"""

    def __init__(self, result=SIDECAR_MARKDOWN, error=None):
        self.calls = []
        self.result = result
        self.error = error

    def __call__(self, content):
        self.calls.append(content)
        if self.error is not None:
            raise self.error
        return self.result


_HOST_IPS = {
    PUBLIC_HOST: "93.184.216.34",
    PRIVATE_HOST: "192.168.1.10",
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
                if ip is None and host.endswith(".example.test"):
                    ip = "93.184.216.34"
        if ip is None:
            return real_getaddrinfo(host, port, family, type, proto,
                                    flags)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 (ip, port or 0))]
    return fake_getaddrinfo


@pytest.fixture()
def env(monkeypatch):
    """httpx / DNS / サイドカー境界をフェイクに差し替える。

    サイドカー関数は現行コードに無いため raising=False で
    設置する。現行では呼ばれないこと自体が Red の理由になる。
    """
    web = FakeWeb()
    sidecar = FakeSidecar()

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers=None, **k):
            return web.handle("GET", url)

        def post(self, url, json=None, headers=None, **k):
            return web.handle("POST", url)

        def request(self, method, url, **k):
            return web.handle(method, url)

    monkeypatch.setattr(httpx, "Client", FakeClient)
    fake_httpx = types.SimpleNamespace(
        **{k: getattr(httpx, k) for k in dir(httpx)
           if not k.startswith("__")})
    fake_httpx.Client = FakeClient
    fake_httpx.get = lambda url, **k: web.handle("GET", url)
    fake_httpx.post = lambda url, **k: web.handle("POST", url)
    monkeypatch.setattr(ai_tools, "httpx", fake_httpx)

    fake_getaddrinfo = _make_fake_getaddrinfo(socket.getaddrinfo)
    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    if hasattr(ai_tools, "getaddrinfo"):
        monkeypatch.setattr(ai_tools, "getaddrinfo", fake_getaddrinfo)

    monkeypatch.setattr(
        ai_tools, "_convert_pdf_via_sidecar", sidecar, raising=False)
    return types.SimpleNamespace(web=web, sidecar=sidecar)


# ------------------------------------------------------------ PDF変換

def test_pdf_by_content_type_is_converted_and_saved(db, env):
    cid = _make_consultation(db)
    env.web.add(PDF_CT_URL, PDF_BYTES,
                "application/pdf; charset=binary")

    card = _fetch_tool(PDF_CT_URL, cid)

    # サイドカーには取得済みバイト列だけが渡る（URL取得はアプリ側）
    assert env.sidecar.calls == [PDF_BYTES], (
        "Content-Type: application/pdf の取得でサイドカー変換が"
        f"呼ばれていません: calls={env.sidecar.calls!r}")
    # 変換結果（表を含む Markdown）が保存され、カードが返る
    rows = _saved_rows(db, cid)
    assert len(rows) == 1, f"保存行が1行ではありません: {len(rows)}行"
    assert SIDECAR_MARKER in rows[0]["content"], rows[0]["content"][:300]
    assert "| 売上高 | 1,234 |" in rows[0]["content"], (
        f"表を含む Markdown が保存されていません: "
        f"{rows[0]['content'][:300]}")
    assert _parse_result_id(card) == int(rows[0]["id"]), card[:300]
    assert SIDECAR_MARKER in card, card[:300]


def test_pdf_by_url_extension_is_converted_and_saved(db, env):
    cid = _make_consultation(db)
    # Content-Type は PDF でないが、URL拡張子が .pdf（クエリ付き）
    env.web.add(PDF_EXT_URL, PDF_BYTES, "application/octet-stream")

    card = _fetch_tool(PDF_EXT_URL, cid)

    assert env.sidecar.calls == [PDF_BYTES], (
        "URL拡張子 .pdf の取得でサイドカー変換が呼ばれて"
        f"いません: calls={env.sidecar.calls!r}")
    rows = _saved_rows(db, cid)
    assert len(rows) == 1, f"保存行が1行ではありません: {len(rows)}行"
    assert SIDECAR_MARKER in rows[0]["content"], rows[0]["content"][:300]
    assert _parse_result_id(card) == int(rows[0]["id"]), card[:300]


def test_pdf_without_consultation_returns_markdown(db, env):
    """相談に紐づかない経路でも、取得・変換は共通であること。"""
    env.web.add(PDF_CT_URL, PDF_BYTES, "application/pdf")

    result = ai_tools.execute_tool("web_fetch", {"url": PDF_CT_URL})

    assert env.sidecar.calls == [PDF_BYTES], (
        f"サイドカー変換が呼ばれていません: {env.sidecar.calls!r}")
    assert SIDECAR_MARKER in result, result[:300]
    assert "| 営業利益 | 567 |" in result, result[:300]


def test_converted_markdown_respects_fetch_char_cap(db, env):
    cid = _make_consultation(db)
    env.web.add(PDF_CT_URL, PDF_BYTES, "application/pdf")
    env.sidecar.result = SIDECAR_MARKER + "あ" * 25000

    card = _fetch_tool(PDF_CT_URL, cid)

    rows = _saved_rows(db, cid)
    assert len(rows) == 1, f"保存行が1行ではありません: {len(rows)}行"
    assert len(rows[0]["content"]) == 20000, (
        "変換結果に本文上限20,000字が適用されていません: "
        f"{len(rows[0]['content'])}字")
    assert "20000字" in card or "20,000字" in card, card[:300]


# ------------------------------------------------------------ 非PDF

def test_html_is_not_sent_to_sidecar(db, env):
    """回帰ガード: 非PDFは従来どおり trafilatura 経路で、
    サイドカーを呼ばない（現行でも通る想定）。"""
    cid = _make_consultation(db)
    env.web.add(HTML_URL, HTML_PAGE, "text/html; charset=utf-8")

    card = _fetch_tool(HTML_URL, cid)

    assert env.sidecar.calls == [], (
        f"非PDFでサイドカーが呼ばれています: {env.sidecar.calls!r}")
    rows = _saved_rows(db, cid)
    assert len(rows) == 1, f"保存行が1行ではありません: {len(rows)}行"
    assert HTML_MARKER in rows[0]["content"], rows[0]["content"][:300]
    assert _parse_result_id(card) == int(rows[0]["id"]), card[:300]


# ------------------------------------------------------------ フォールバック

@pytest.mark.parametrize("sidecar_setup", [
    pytest.param({"error": RuntimeError("sidecar unavailable")},
                 id="sidecar-error"),
    pytest.param({"error": TimeoutError("sidecar timeout")},
                 id="sidecar-timeout"),
    pytest.param({"result": ""}, id="sidecar-empty"),
    pytest.param({"result": "  \n\n"}, id="sidecar-whitespace-only"),
])
def test_sidecar_failure_falls_back_to_legacy_extraction(
        db, env, sidecar_setup):
    cid = _make_consultation(db)
    env.web.add(PDF_CT_URL, FALLBACK_HTML, "application/pdf")
    env.sidecar.result = sidecar_setup.get("result", SIDECAR_MARKDOWN)
    env.sidecar.error = sidecar_setup.get("error")

    card = _fetch_tool(PDF_CT_URL, cid)

    # まずサイドカー変換を試みていること
    assert env.sidecar.calls == [FALLBACK_HTML.encode("utf-8")], (
        "サイドカー変換を試みていません（フォールバック以前の"
        f"問題）: calls={env.sidecar.calls!r}")
    # 相談は止まらず、従来経路で抽出した本文が保存・カード化される
    assert "エラー" not in card, (
        f"フォールバックせずエラーになっています: {card[:300]}")
    rows = _saved_rows(db, cid)
    assert len(rows) == 1, f"保存行が1行ではありません: {len(rows)}行"
    assert FALLBACK_MARKER in rows[0]["content"], (
        f"従来経路の抽出本文が保存されていません: "
        f"{rows[0]['content'][:300]}")
    assert _parse_result_id(card) == int(rows[0]["id"]), card[:300]


def test_sidecar_failure_and_unextractable_returns_legacy_error(
        db, env):
    """サイドカー失敗かつ従来経路でも抽出不能なら、従来どおり
    エラー文字列を返し、保存しない。"""
    cid = _make_consultation(db)
    empty_html = "<html><head></head><body></body></html>"
    env.web.add(PDF_CT_URL, empty_html, "application/pdf")
    env.sidecar.error = RuntimeError("sidecar unavailable")

    result = _fetch_tool(PDF_CT_URL, cid)

    assert env.sidecar.calls == [empty_html.encode("utf-8")], (
        f"サイドカー変換を試みていません: {env.sidecar.calls!r}")
    assert "エラー" in result, result[:300]
    assert _saved_rows(db, cid) == [], "抽出不能な取得が保存されています"


# ------------------------------------------------------------ ログ判別

def test_conversion_route_is_distinguishable_in_log(db, env):
    cid = _make_consultation(db)
    env.web.add(PDF_CT_URL, PDF_BYTES, "application/pdf")
    env.web.add(PDF_EXT_URL, FALLBACK_HTML, "application/pdf")

    # 1回目: サイドカー成功。2回目: サイドカー失敗→フォールバック
    _fetch_tool(PDF_CT_URL, cid)
    env.sidecar.error = RuntimeError("sidecar unavailable")
    _fetch_tool(PDF_EXT_URL, cid)

    rows = _web_fetch_log_rows(db, cid, count=2)
    assert len(rows) >= 2, (
        f"web_fetch の成功ログが2回分記録されていません: {len(rows)}件")
    sidecar_log, fallback_log = rows[0], rows[1]
    sidecar_attrs = sidecar_log["attributes"]
    fallback_attrs = fallback_log["attributes"]
    sidecar_text = (
        str(sidecar_log["body"]) + " "
        + json.dumps(sidecar_attrs, ensure_ascii=False))
    fallback_text = (
        str(fallback_log["body"]) + " "
        + json.dumps(fallback_attrs, ensure_ascii=False))

    # 属性名・値は固定しない。次を満たせば判別できるとみなす:
    # - サイドカー側の記録に変換経路を示す語がある
    # - フォールバック側にフォールバックを示す語がある、または
    #   経路系の属性名でサイドカー側と値が異なる
    #   （例: pdf_converted: true / false）
    differing_route_keys = [
        key for key in set(sidecar_attrs) | set(fallback_attrs)
        if _ROUTE_KEY_RE.search(str(key))
        and sidecar_attrs.get(key) != fallback_attrs.get(key)
    ]
    assert _SIDECAR_RE.search(sidecar_text), (
        "サイドカー経由であることがログで判別できません: "
        f"{sidecar_log['body']} {sidecar_attrs}")
    assert _FALLBACK_RE.search(fallback_text) or differing_route_keys, (
        "フォールバック経由であることがログで判別できません: "
        f"サイドカー={sidecar_log['body']} {sidecar_attrs} / "
        f"フォールバック={fallback_log['body']} {fallback_attrs}")


# ------------------------------------------------------------ SSRF

@pytest.mark.parametrize("url", [PRIVATE_PDF_URL, PRIVATE_IP_PDF_URL],
                         ids=["private-host", "private-ip-literal"])
def test_private_pdf_url_is_rejected_before_sidecar(db, env, url):
    """回帰ガード: プライベートIP宛PDFは取得も変換もしない
    （現行でも通る想定）。"""
    cid = _make_consultation(db)
    env.web.add(url, PDF_BYTES, "application/pdf")

    result = _fetch_tool(url, cid)

    assert "エラー" in result, result[:300]
    assert env.web.calls == [], (
        f"拒否前に取得しています: {env.web.calls}")
    assert env.sidecar.calls == [], (
        f"拒否前にサイドカーへ渡しています: {env.sidecar.calls!r}")
    assert _saved_rows(db, cid) == [], "拒否した取得が保存されています"


def test_redirect_to_private_pdf_is_rejected_before_sidecar(db, env):
    """回帰ガード: リダイレクト先がプライベートIP宛PDFでも
    取得・変換しない（現行でも通る想定）。"""
    cid = _make_consultation(db)
    env.web.add(REDIRECT_PDF_URL, b"", "text/html", status=302,
                headers={"Location": PRIVATE_PDF_URL})
    env.web.add(PRIVATE_PDF_URL, PDF_BYTES, "application/pdf")

    result = _fetch_tool(REDIRECT_PDF_URL, cid)

    assert "エラー" in result, result[:300]
    assert PRIVATE_PDF_URL not in env.web.calls, (
        f"リダイレクト先を取得しています: {env.web.calls}")
    assert env.sidecar.calls == [], (
        f"拒否前にサイドカーへ渡しています: {env.sidecar.calls!r}")
    assert _saved_rows(db, cid) == [], "拒否した取得が保存されています"
