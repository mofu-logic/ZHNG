"""Issue #491: 描画取得基盤（web_fetchフォールバック）のテスト。"""
import types

import httpx
import pytest

import app.core.ai_page_renderer as renderer
import app.core.ai_tools as ai_tools


def _install_fake(monkeypatch, status=200, payload=None):
    calls = []
    payload = payload or {"text": "描画後の本文" * 200, "title": "IRニュース"}

    class FakeClient:
        def __init__(self, *a, **k):
            calls.append(("init", k))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None):
            calls.append((url, json))
            return httpx.Response(status, json=payload,
                                  request=httpx.Request("POST", url))

    monkeypatch.setattr(renderer, "httpx",
                        types.SimpleNamespace(Client=FakeClient))
    return calls


def test_render_posts_url_to_env_endpoint(monkeypatch):
    monkeypatch.setenv("PAGE_RENDERER_URL", "http://renderer.test:9000/")
    calls = _install_fake(monkeypatch)
    text, title, links = renderer.render_page_via_sidecar(
        "https://example.test/ir")
    assert title == "IRニュース"
    assert links == []
    assert "描画後の本文" in text
    # User-Agent は tuning.toml の [page_renderer] user_agent が
    # 正で、リクエストで渡す（Issue #748）。
    from app.tuning import TUNING
    assert calls[-1] == ("http://renderer.test:9000/render", {
        "url": "https://example.test/ir",
        "user_agent": TUNING.page_renderer.user_agent})
    assert calls[0][1]["trust_env"] is False


def test_render_disabled_without_env(monkeypatch):
    monkeypatch.delenv("PAGE_RENDERER_URL", raising=False)
    assert renderer.renderer_enabled() is False
    with pytest.raises(RuntimeError):
        renderer.render_page_via_sidecar("https://example.test/")


@pytest.mark.parametrize("status,payload", [
    (502, {"error": "failed"}),
    (200, {"text": "  ", "title": ""}),
    (200, {"title": "x"}),
])
def test_render_failure_raises(monkeypatch, status, payload):
    monkeypatch.setenv("PAGE_RENDERER_URL", "http://renderer.test")
    _install_fake(monkeypatch, status=status, payload=payload)
    with pytest.raises(RuntimeError):
        renderer.render_page_via_sidecar("https://example.test/")


def test_needs_render_threshold():
    assert renderer.needs_render("") is True
    assert renderer.needs_render("あ" * 999) is True
    assert renderer.needs_render("あ" * 1000) is False


# ------------------------------------------------ web_fetch統合

def _install_fetch(monkeypatch, html):
    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers=None):
            return httpx.Response(
                200, text=html, headers={"Content-Type": "text/html"},
                request=httpx.Request("GET", url))

    monkeypatch.setattr(ai_tools, "httpx",
                        types.SimpleNamespace(Client=FakeClient))
    monkeypatch.setattr(ai_tools, "getaddrinfo",
                        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])


def test_short_static_text_falls_back_to_render(monkeypatch):
    _install_fetch(monkeypatch, "<html><title>IR</title><body>短い</body></html>")
    monkeypatch.setattr(ai_tools, "_render_page_via_sidecar",
                        lambda url: ("描画後のIR一覧" * 100, "IRニュース", []))
    monkeypatch.setattr(ai_tools, "_renderer_enabled", lambda: True)
    fetched = ai_tools._fetch_text_and_title("https://example.test/ir")
    assert "描画後のIR一覧" in fetched[0]
    assert fetched[1] == "IRニュース"
    assert fetched.conversion_route == "rendered"


def test_long_static_text_skips_render(monkeypatch):
    body = "十分に長い本文です。" * 200
    _install_fetch(monkeypatch, f"<html><body><p>{body}</p></body></html>")
    monkeypatch.setattr(ai_tools, "_renderer_enabled", lambda: True)

    def boom(url):
        raise AssertionError("render should not be called")

    monkeypatch.setattr(ai_tools, "_render_page_via_sidecar", boom)
    fetched = ai_tools._fetch_text_and_title("https://example.test/a")
    assert fetched.conversion_route == "trafilatura"


def test_render_failure_keeps_static_result(monkeypatch):
    _install_fetch(monkeypatch, "<html><body>短いが本文</body></html>")
    monkeypatch.setattr(ai_tools, "_renderer_enabled", lambda: True)

    def fail(url):
        raise RuntimeError("sidecar down")

    monkeypatch.setattr(ai_tools, "_render_page_via_sidecar", fail)
    fetched = ai_tools._fetch_text_and_title("https://example.test/ir")
    assert "短いが本文" in fetched[0]
    assert fetched.conversion_route == "trafilatura"


def test_render_shorter_than_static_is_not_adopted(monkeypatch):
    _install_fetch(monkeypatch, "<html><body>" + "静的本文" * 100 + "</body></html>")
    monkeypatch.setattr(ai_tools, "_renderer_enabled", lambda: True)
    monkeypatch.setattr(ai_tools, "_render_page_via_sidecar",
                        lambda url: ("短い", "", []))
    fetched = ai_tools._fetch_text_and_title("https://example.test/ir")
    assert "静的本文" in fetched[0]


# ------------------------------------------------ サイドカー側検証

def _load_server():
    import importlib.util
    import pathlib
    path = (pathlib.Path(__file__).parent.parent
            / "page-renderer" / "server.py")
    spec = importlib.util.spec_from_file_location("pr_server", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_blocked_domains_match_canonical():
    from app.core.ai_web_fetch_blocklist import BLOCKED_FETCH_DOMAINS
    server = _load_server()
    assert set(server.BLOCKED_DOMAINS) == set(BLOCKED_FETCH_DOMAINS)


@pytest.mark.parametrize("url", [
    "https://finance.yahoo.co.jp/quote/3449.T",
    "https://sub.nikkei.com/article",
    "http://127.0.0.1:8000/healthz",
    "http://100.64.0.1/",
    "http://10.0.0.1/",
    "file:///etc/passwd",
    "ws://example.test/socket",
])
def test_server_url_allowed_rejects(url):
    assert _load_server().url_allowed(url) is False


def test_server_url_allowed_public(monkeypatch):
    server = _load_server()
    monkeypatch.setattr(
        server.socket, "getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])
    assert server.url_allowed("https://example.test/ir") is True
