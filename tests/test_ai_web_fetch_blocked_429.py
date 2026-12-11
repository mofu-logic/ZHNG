"""Issue #429: web_fetch が自動取得を禁止するサイトへの取得を拒否する。

仕様（Issue #429 本文）:
1. AI相談の web_fetch は、利用規約で自動取得を禁止している
   サイトへの取得を理由付きで拒否する。
2. 拒否対象ドメイン（サブドメイン含む）:
   irbank.net / kabutan.jp / edinetdb.jp / edinetdb.com /
   buffett-code.com / minkabu.jp / finance.yahoo.co.jp /
   nikkei.com
3. 拒否時は理由（利用規約で自動取得が禁止されている旨と、
   公式開示など代替へ向かえる案内）をモデルへ返す。
   拒否はツール結果の文字列として返り、例外で相談を止めない
   （既存の取得失敗・SSRF拒否と同じ形）。
4. ログに拒否を記録する。既存の ai_tool.web_fetch ログの型に
   合わせる: イベント名 ai_tool.web_fetch、severity=ERROR、
   属性 consultation_id / url / success=False / reason
   （reason には拒否理由が入る。本文は含めない）。
5. 対象外ドメインの取得は従来どおり。類似ドメイン
   （irbank.net.evil.example、notirbank.net 等）は拒否しない。
   finance.yahoo.co.jp の親（yahoo.co.jp）や兄弟
   （news.yahoo.co.jp）も対象外である。
6. リダイレクト: 既存実装は follow_redirects=False で手動追随し、
   遷移先でも _validate_public_url で再判定する（SSRF対策）。
   したがって対象外ドメインから対象ドメインへリダイレクトする
   場合も、遷移先へは取得を出さずに同じ理由で拒否する。
   対象外同士のリダイレクトは従来どおり追随する。

ホスト判定の細部（ここで固定する契約）:
- 大文字ホスト（IRBANK.NET）、末尾ドット（irbank.net.）、
  ポート付き、userinfo 付き（https://example@irbank.net/）でも
  対象ドメインとして拒否する。IDNAのラベル区切り文字
  （U+3002／U+FF0E／U+FF61）でドットを置き換えた表記も、
  取得側で通常のドメインに正規化されるため同じく拒否する。
  逆に userinfo にだけ対象名が現れる URL（https://irbank.net@allowed.example.test/）は
  実ホストが対象外なので拒否しない。
- 拒否時は対象サイトへの HTTP 取得を一切出さない
  （フェイククライアントの呼び出しが空であることで確認する）。
- 相談に紐づく経路（保存付き）でも紐づかない経路でも拒否し、
  拒否した取得は保存しない（ai_tool_results に行を作らない）。

フェイク境界（既存テストの流儀）: ``app.core.ai_tools.httpx`` と
``app.core.ai_tools.getaddrinfo`` を monkeypatch で差し替え、
取得 URL を記録する。対象ドメインでもフェイクは本文を返すため、
拒否が未実装なら本文マーカーが返って失敗する（実ネットワーク・
実時刻には依存しない）。ログは emit_event の差し替えで捕捉する
ものと、実 DB（app_logs）で確認するものの両方を置く。

Red の確認（想定）: 現行コードには対象ドメインの拒否が無いため、
対象・サブドメイン・表記揺れ・リダイレクト遷移・ログ・保存の
テストが「取得してしまう／拒否理由が返らない」ことで失敗する。
対象外・類似ドメイン・対象外同士のリダイレクトのテストは、
過剰な拒否を防ぐ回帰ガードとして現行でも通る想定。
セットアップ由来のエラー（DB 接続等）では失敗しないこと。
"""
import re
import socket
import time
import types
from urllib.parse import urlparse

import httpx
import pytest

import app.core.ai_tools as ai_tools

FETCH_MARKER = "取得本文マーカー株式分析429"
ALLOWED_HOST = "allowed.example.test"
ALLOWED_URL = f"https://{ALLOWED_HOST}/article"

BLOCKED_DOMAINS = [
    "irbank.net",
    "kabutan.jp",
    "edinetdb.jp",
    "edinetdb.com",
    "buffett-code.com",
    "minkabu.jp",
    "finance.yahoo.co.jp",
    "nikkei.com",
]

# 代替へ向かえる案内（公式開示など）を示す語。文言そのものは
# 実装判断とし、案内の存在だけを確認する。
_ALTERNATIVE_RE = re.compile(
    r"公式開示|適時開示|決算短信|有価証券報告書|四半期報告書"
    r"|IR資料|公式.*(?:開示|資料|発表|サイト)|開示資料"
    r"|EDINET|TDnet",
    re.I,
)


def _assert_blocked_reason(text):
    """モデルへ返す拒否理由の必須要素を確認する。"""
    assert "利用規約" in text, (
        f"拒否理由に「利用規約」への言及がありません: {text[:500]}")
    assert "自動取得" in text, (
        f"拒否理由に「自動取得」への言及がありません: {text[:500]}")
    assert "禁止" in text, (
        f"拒否理由に「禁止」への言及がありません: {text[:500]}")
    assert _ALTERNATIVE_RE.search(text), (
        "拒否理由に公式開示など代替へ向かえる案内がありません: "
        f"{text[:500]}")
    assert FETCH_MARKER not in text, (
        f"拒否したはずの本文が返っています: {text[:500]}")


# ------------------------------------------------------------ fake web

def _article_html():
    paras = "".join(
        f"<p>{FETCH_MARKER}に関する本文です。"
        "株式の分析では事実の確認が重要であり、決算短信や適時開示を"
        "丁寧に読み解くことで判断の精度が高まります。"
        f"これは段落{i}です。</p>"
        for i in range(3)
    )
    return (
        "<html><head><title>記事タイトル</title></head><body>"
        f"<article><h1>{FETCH_MARKER}</h1>{paras}</article>"
        "</body></html>"
    )


class FakeWeb:
    """web_fetch 用 HTTP のフェイク。取得した URL を記録する。

    どのホストでも本文を返す（対象ドメインでも返すため、拒否が
    未実装なら取得成功として現れる）。redirects に登録した
    ホストだけ 302 を返す。
    """

    def __init__(self):
        self.calls = []
        self.redirects = {}  # host -> Location

    def handle(self, method, url):
        self.calls.append(str(url))
        host = urlparse(str(url)).hostname or ""
        if host in self.redirects:
            return httpx.Response(
                302,
                headers={"Location": self.redirects[host]},
                request=httpx.Request(method, url),
            )
        return httpx.Response(
            200,
            content=_article_html().encode("utf-8"),
            headers={"Content-Type": "text/html; charset=utf-8"},
            request=httpx.Request(method, url),
        )


class FetchEnv:
    def __init__(self, web, events):
        self.web = web
        self.events = events  # emit_event の捕捉（capture_log=True 時）


def _install(monkeypatch, capture_log=True):
    web = FakeWeb()
    events = []

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers=None, **k):
            return web.handle("GET", url)

    fake_httpx = types.SimpleNamespace(
        **{k: getattr(httpx, k) for k in dir(httpx)
           if not k.startswith("__")})
    fake_httpx.Client = FakeClient
    monkeypatch.setattr(ai_tools, "httpx", fake_httpx)

    def fake_getaddrinfo(host, port, family=0, type=0, proto=0,
                         flags=0):
        # 全ホストを公開IPへ解決する（実DNSに依存しない）。
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("93.184.216.34", port or 0))]

    monkeypatch.setattr(ai_tools, "getaddrinfo", fake_getaddrinfo)

    if capture_log:
        def fake_emit_event(event, severity="INFO", **attributes):
            events.append({
                "event": event, "severity": severity,
                "attributes": attributes,
            })

        monkeypatch.setattr(ai_tools, "emit_event", fake_emit_event)
    return FetchEnv(web, events)


@pytest.fixture()
def fetch_env(monkeypatch):
    return _install(monkeypatch, capture_log=True)


def _fetch(url, consultation_id=None):
    return ai_tools.execute_tool(
        "web_fetch", {"url": url}, consultation_id=consultation_id)


# ------------------------------------------------------------ 拒否対象

@pytest.mark.parametrize("domain", BLOCKED_DOMAINS)
def test_blocked_domain_is_rejected_with_reason(fetch_env, domain):
    url = f"https://{domain}/stock/9999"
    result = _fetch(url)

    _assert_blocked_reason(result)
    assert fetch_env.web.calls == [], (
        f"対象ドメイン {domain} へ取得が出ています: "
        f"{fetch_env.web.calls}")


@pytest.mark.parametrize("domain", BLOCKED_DOMAINS)
def test_blocked_subdomain_is_rejected_with_reason(fetch_env, domain):
    url = f"https://www.{domain}/stock/9999"
    result = _fetch(url)

    _assert_blocked_reason(result)
    assert fetch_env.web.calls == [], (
        f"対象ドメインのサブドメイン www.{domain} へ取得が"
        f"出ています: {fetch_env.web.calls}")


@pytest.mark.parametrize("url", [
    "https://deep.sub.irbank.net/page",
    "https://IRBANK.NET/page",
    "https://irbank.net./page",
    "https://irbank.net:443/page",
    "http://kabutan.jp/stock/",
    "https://example@irbank.net/page",
    "https://user:pass@finance.yahoo.co.jp/quote/9999",
    # IDNAのラベル区切り文字（U+3002／U+FF0E／U+FF61）は
    # httpx・実DNSで "." と同じに扱われるため、通常表記と
    # 同じく拒否する（サブドメイン含む、レビューR1）
    "https://irbank\u3002net/page",
    "https://www\uff0ekabutan\uff0ejp/page",
    "https://finance\uff61yahoo\uff61co\uff61jp/quote/9999",
])
def test_blocked_host_notation_variants_are_rejected(fetch_env, url):
    result = _fetch(url)

    _assert_blocked_reason(result)
    assert fetch_env.web.calls == [], (
        f"表記揺れの対象URL {url} へ取得が出ています: "
        f"{fetch_env.web.calls}")


# ------------------------------------------------------------ 対象外

@pytest.mark.parametrize("url", [
    ALLOWED_URL,
    "https://irbank.net.evil.example.test/page",
    "https://notirbank.net.example.test/page",
    "https://notirbank.example.test/page",
    "https://kabutan.jp.evil.example.test/page",
    "https://finance.yahoo.co.jp.evil.example.test/page",
    # finance.yahoo.co.jp の親・兄弟は対象外
    "https://yahoo.co.jp.example.test/page",
    "https://news.yahoo.co.jp.example.test/page",
    # userinfo にだけ対象名が現れる（実ホストは対象外）
    "https://irbank.net@allowed.example.test/page",
])
def test_non_blocked_domain_is_fetched_as_before(fetch_env, url):
    result = _fetch(url)

    assert FETCH_MARKER in result, (
        f"対象外URL {url} の取得が従来どおり行われていません: "
        f"{result[:500]}")
    assert fetch_env.web.calls == [url], fetch_env.web.calls


def test_real_lookalike_hosts_are_not_blocked(fetch_env):
    """類似ドメインそのもの（.example.test 抜き）も拒否しない。

    フェイクDNS／フェイクHTTPのため実ネットワークには出ない。
    """
    for url in ("https://notirbank.net/page",
                "https://irbank.net.evil.example/page",
                "https://yahoo.co.jp/page",
                "https://news.yahoo.co.jp/page"):
        fetch_env.web.calls.clear()
        result = _fetch(url)
        assert FETCH_MARKER in result, (
            f"類似ドメイン {url} が拒否されています: {result[:500]}")
        assert fetch_env.web.calls == [url], fetch_env.web.calls


# ------------------------------------------------------------ リダイレクト

def test_redirect_to_blocked_domain_is_rejected(fetch_env):
    """対象外→対象ドメインへのリダイレクトは遷移先で拒否する。

    既存実装はリダイレクトを手動追随し遷移先でも再判定するため、
    遷移先への取得を出さずに拒否理由を返すのが定義である。
    """
    fetch_env.web.redirects[ALLOWED_HOST] = (
        "https://irbank.net/stock/9999")
    result = _fetch(ALLOWED_URL)

    _assert_blocked_reason(result)
    assert fetch_env.web.calls == [ALLOWED_URL], (
        "リダイレクト先の対象ドメインへ取得が出ています: "
        f"{fetch_env.web.calls}")


def test_redirect_to_blocked_subdomain_is_rejected(fetch_env):
    fetch_env.web.redirects[ALLOWED_HOST] = (
        "https://www.kabutan.jp/stock/9999")
    result = _fetch(ALLOWED_URL)

    _assert_blocked_reason(result)
    assert fetch_env.web.calls == [ALLOWED_URL], (
        "リダイレクト先の対象サブドメインへ取得が出ています: "
        f"{fetch_env.web.calls}")


def test_redirect_between_allowed_domains_still_works(fetch_env):
    target = "https://other.example.test/article"
    fetch_env.web.redirects[ALLOWED_HOST] = target
    result = _fetch(ALLOWED_URL)

    assert FETCH_MARKER in result, (
        f"対象外同士のリダイレクトが追随されていません: "
        f"{result[:500]}")
    assert fetch_env.web.calls == [ALLOWED_URL, target], (
        fetch_env.web.calls)


# ------------------------------------------------------------ ログ

def test_blocked_fetch_is_logged_as_failure(fetch_env):
    """相談に紐づかない経路でも既存の型で拒否を記録する。"""
    url = "https://irbank.net/stock/9999"
    result = _fetch(url)
    _assert_blocked_reason(result)

    rows = [e for e in fetch_env.events
            if e["event"] == "ai_tool.web_fetch"]
    assert len(rows) == 1, (
        f"ai_tool.web_fetch の記録が1件ではありません: "
        f"{fetch_env.events}")
    row = rows[0]
    assert row["severity"] == "ERROR", row
    attrs = row["attributes"]
    assert attrs.get("success") is False, attrs
    assert attrs.get("url") == url, attrs
    assert "consultation_id" in attrs, attrs
    reason = str(attrs.get("reason") or "")
    assert "利用規約" in reason and "自動取得" in reason \
        and "禁止" in reason, (
            f"ログの reason に拒否理由が入っていません: {attrs}")
    assert FETCH_MARKER not in reason, attrs


def test_allowed_fetch_log_stays_success(fetch_env):
    result = _fetch(ALLOWED_URL)
    assert FETCH_MARKER in result, result[:500]

    rows = [e for e in fetch_env.events
            if e["event"] == "ai_tool.web_fetch"]
    assert len(rows) == 1, fetch_env.events
    attrs = rows[0]["attributes"]
    assert attrs.get("success") is True, attrs
    assert attrs.get("url") == ALLOWED_URL, attrs


# ------------------------------------------------------------ 相談経路（DB）

def _make_consultation(db):
    row = db.execute(
        "INSERT INTO ai_consultations (code, status)"
        " VALUES ('9999', 'succeeded') RETURNING id").fetchone()
    db.commit()
    return int(row["id"])


def _web_fetch_log_rows(db, consultation_id):
    rows = []
    for _ in range(40):
        rows = [
            r for r in db.execute(
                "SELECT * FROM app_logs ORDER BY id").fetchall()
            if str(r["body"]) == "ai_tool.web_fetch"
            and isinstance(r["attributes"], dict)
            and r["attributes"].get("consultation_id")
            == consultation_id
        ]
        if rows:
            return rows
        time.sleep(0.05)
    return rows


def test_blocked_fetch_in_consultation_is_not_saved_and_logged(
        db, monkeypatch):
    """相談に紐づく保存付き経路でも拒否し、保存せず、ログに残す。"""
    env = _install(monkeypatch, capture_log=False)
    cid = _make_consultation(db)
    url = "https://finance.yahoo.co.jp/quote/9999"

    result = _fetch(url, consultation_id=cid)

    _assert_blocked_reason(result)
    assert env.web.calls == [], (
        f"対象ドメインへ取得が出ています: {env.web.calls}")
    saved = db.execute(
        "SELECT * FROM ai_tool_results WHERE consultation_id = %s",
        (cid,)).fetchall()
    assert saved == [], f"拒否した取得が保存されています: {saved}"

    rows = _web_fetch_log_rows(db, cid)
    assert len(rows) == 1, (
        f"ai_tool.web_fetch の記録が1件ではありません: {rows}")
    row = rows[0]
    assert row["severity"] == "ERROR", dict(row)
    attrs = row["attributes"]
    assert attrs.get("success") in (False, "false"), attrs
    assert attrs.get("url") == url, attrs
    reason = str(attrs.get("reason") or "")
    assert "利用規約" in reason and "自動取得" in reason \
        and "禁止" in reason, (
            f"ログの reason に拒否理由が入っていません: {attrs}")
    assert FETCH_MARKER not in reason, attrs
