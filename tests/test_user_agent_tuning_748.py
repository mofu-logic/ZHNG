"""Issue #748: User-Agent のチューニング設定。

仕様:
1. 静的取得（web_fetch）と描画取得（page-renderer）の
   User-Agent は web/app/tuning.toml が唯一の正で、既定値は
   現行のまま（挙動変更なし）。
2. 描画取得へは web がリクエストパラメータで渡し、サイドカーは
   ブラウザコンテキストの User-Agent に設定する。欠落・不正な
   値は黙って既定値で動かさずエラーにする。
3. 空文字・空白のみ・前後空白・制御文字・非ASCII・型違い等の
   不正値は、読み込み時（起動時）にエラーで止める。
"""
import importlib.util
import pathlib
import types

import httpx
import pytest

import app.core.ai_page_renderer as renderer
import app.core.ai_tools as ai_tools
from app.tuning import TUNING, TUNING_PATH, load_tuning

STATIC_UA = "stock-app-ai-tool/1.0"
RENDERER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) HeadlessChrome/161.0.8219.4 Safari/537.36")


def test_shipped_user_agents_are_current_values():
    assert TUNING.web_fetch.user_agent == STATIC_UA
    assert TUNING.page_renderer.user_agent == RENDERER_UA
    assert ai_tools.FETCH_USER_AGENT == STATIC_UA
    assert renderer.RENDERER_USER_AGENT == RENDERER_UA


def _write(tmp_path, text):
    path = tmp_path / "tuning.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _valid_text():
    return TUNING_PATH.read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", [
    '""', '"  "', '" stock-app-ai-tool/1.0 "', "123", "true",
    '"a\\r\\nb"', '"\\u65e5\\u672c\\u8a9e"', '"' + "a" * 1025 + '"',
])
def test_invalid_static_user_agent_fails(tmp_path, bad):
    text = _valid_text().replace(
        f'user_agent = "{STATIC_UA}"', f"user_agent = {bad}", 1)
    assert text != _valid_text()
    with pytest.raises(ValueError):
        load_tuning(_write(tmp_path, text))


def test_missing_renderer_user_agent_fails(tmp_path):
    lines = [line for line in _valid_text().splitlines()
             if "HeadlessChrome" not in line]
    with pytest.raises(ValueError):
        load_tuning(_write(tmp_path, "\n".join(lines) + "\n"))


def test_invalid_renderer_user_agent_fails(tmp_path):
    text = _valid_text().replace(
        f'user_agent = "{RENDERER_UA}"', 'user_agent = ""', 1)
    assert text != _valid_text()
    with pytest.raises(ValueError):
        load_tuning(_write(tmp_path, text))


def test_web_fetch_sends_tuning_user_agent(monkeypatch):
    seen = {}
    html = "<html><title>IR</title><body>" + "本文です。" * 300 \
        + "</body></html>"

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers=None):
            seen["headers"] = headers
            return httpx.Response(
                200, text=html, headers={"Content-Type": "text/html"},
                request=httpx.Request("GET", url))

    monkeypatch.setattr(ai_tools, "httpx",
                        types.SimpleNamespace(Client=FakeClient))
    monkeypatch.setattr(
        ai_tools, "getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(ai_tools, "_renderer_enabled", lambda: False)
    ai_tools._fetch_text_and_title("https://example.test/ir")
    assert seen["headers"] == {"User-Agent": STATIC_UA}


def test_render_request_carries_tuning_user_agent(monkeypatch):
    calls = []

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None):
            calls.append((url, json))
            return httpx.Response(
                200, json={"text": "描画後の本文" * 200, "title": "IR"},
                request=httpx.Request("POST", url))

    monkeypatch.setenv("PAGE_RENDERER_URL", "http://renderer.test")
    monkeypatch.setattr(renderer, "httpx",
                        types.SimpleNamespace(Client=FakeClient))
    renderer.render_page_via_sidecar("https://example.test/ir")
    assert calls == [("http://renderer.test/render", {
        "url": "https://example.test/ir", "user_agent": RENDERER_UA})]


def _load_server():
    path = (pathlib.Path(__file__).parent.parent
            / "page-renderer" / "server.py")
    spec = importlib.util.spec_from_file_location("pr_server_748", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("value", [
    None, "", "  ", " a", "a ", "a\r\nb", "日本語", 123,
    "a" * 1025,
])
def test_server_rejects_invalid_user_agent(value):
    assert _load_server().valid_user_agent(value) is False


def test_server_accepts_user_agent():
    server = _load_server()
    assert server.valid_user_agent(RENDERER_UA) is True
    assert server.valid_user_agent(STATIC_UA) is True


def test_server_sets_context_user_agent():
    server = _load_server()
    seen = {}

    class FakePage:
        url = "https://example.test/ir"

        def goto(self, url, wait_until=None, timeout=None):
            return types.SimpleNamespace(status=200)

        def wait_for_load_state(self, state, timeout=None):
            pass

        def title(self):
            return "IR"

        def inner_text(self, selector, timeout=None):
            return "IR一覧の本文"

        def eval_on_selector_all(self, selector, script):
            return []

    page = FakePage()
    context = types.SimpleNamespace(
        route=lambda *a, **k: None,
        route_web_socket=lambda *a, **k: None,
        new_page=lambda: page)

    def new_context(**kwargs):
        seen.update(kwargs)
        return context

    browser = types.SimpleNamespace(
        new_context=new_context, close=lambda: None)
    playwright = types.SimpleNamespace(
        chromium=types.SimpleNamespace(launch=lambda **k: browser))

    class _CM:
        def __enter__(self):
            return playwright

        def __exit__(self, *exc):
            return False

    text, title, links = server._render_locked(
        "https://example.test/ir", lambda: _CM(), RENDERER_UA)
    assert text == "IR一覧の本文"
    assert seen["user_agent"] == RENDERER_UA
