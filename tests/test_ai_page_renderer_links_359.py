"""Issue #359: 描画取得でページ内リンク一覧も返すテスト。

AI夜間チェックでは、動的表示のIR一覧から当日の発表PDFへ
たどる必要がある。一覧本文だけではリンク先URLが分からないため、
描画取得サイドカーがリンク（テキスト＋URL）を構造化して返し、
web_fetch フォールバック経由で本文末尾の付記としてモデルが
見られる形にする。どのリンクを開くかの判断はモデルに任せ、
ここでは機械的な収集・制限・除外だけを固定する。
"""
import importlib.util
import pathlib
import types

import httpx

import app.core.ai_page_renderer as renderer
import app.core.ai_tools as ai_tools


def _load_server():
    path = (pathlib.Path(__file__).parent.parent
            / "page-renderer" / "server.py")
    spec = importlib.util.spec_from_file_location("pr_server_links", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------ サイドカー側の正規化

def test_normalize_links_keeps_text_and_url():
    server = _load_server()
    links = server.normalize_links([
        {"text": " 決算短信\n（PDF） ", "url": "https://example.test/a.pdf"},
        {"text": "", "url": "https://example.test/b.pdf"},
    ])
    assert links == [
        {"text": "決算短信 （PDF）", "url": "https://example.test/a.pdf"},
        {"text": "", "url": "https://example.test/b.pdf"},
    ]


def test_normalize_links_dedupes_by_url_filling_empty_text():
    server = _load_server()
    links = server.normalize_links([
        {"text": "", "url": "https://example.test/a.pdf"},
        {"text": "決算短信", "url": "https://example.test/a.pdf"},
        {"text": "別の表記", "url": "https://example.test/a.pdf"},
        {"text": "IRトップ", "url": "https://example.test/ir"},
        {"text": "IRトップ2", "url": "https://example.test/ir"},
    ])
    assert links == [
        {"text": "決算短信", "url": "https://example.test/a.pdf"},
        {"text": "IRトップ", "url": "https://example.test/ir"},
    ]


def test_normalize_links_drops_blocked_and_unsafe_urls():
    server = _load_server()
    links = server.normalize_links([
        {"text": "禁止", "url": "https://finance.yahoo.co.jp/quote/1"},
        {"text": "禁止サブ", "url": "https://sub.nikkei.com/article"},
        {"text": "非公開IP", "url": "http://192.168.1.10/admin"},
        {"text": "ループバック", "url": "http://127.0.0.1:8000/healthz"},
        {"text": "CGNAT", "url": "http://100.64.0.1/"},
        {"text": "JS", "url": "javascript:void(0)"},
        {"text": "メール", "url": "mailto:ir@example.test"},
        {"text": "電話", "url": "tel:0120000000"},
        {"text": "認証情報付き", "url": "https://user:pass@example.test/a"},
        {"text": "空白入り", "url": "https://example.test/a b.pdf"},
        {"text": "ホストなし", "url": "https:///a.pdf"},
        {"text": "正常", "url": "https://example.test/ok.pdf"},
    ])
    assert links == [
        {"text": "正常", "url": "https://example.test/ok.pdf"}]


def test_normalize_links_drops_self_and_fragment_links():
    server = _load_server()
    links = server.normalize_links([
        {"text": "ページ内", "url": "https://example.test/ir#news"},
        {"text": "自ページ", "url": "https://example.test/ir"},
        {"text": "資料", "url": "https://example.test/ir/a.pdf#page=2"},
    ], base_url="https://example.test/ir")
    assert links == [
        {"text": "資料", "url": "https://example.test/ir/a.pdf#page=2"}]


def test_normalize_links_enforces_limits():
    server = _load_server()
    raw = [{"text": "あ" * 500,
            "url": "https://example.test/" + "a" * 2000}]
    raw += [{"text": f"資料{i}", "url": f"https://example.test/{i}.pdf"}
            for i in range(150)]
    links = server.normalize_links(raw)
    assert len(links) == server.MAX_LINKS
    assert all(len(link["url"]) <= server.MAX_LINK_URL_CHARS
               for link in links)
    long_text = server.normalize_links(
        [{"text": "あ" * 500, "url": "https://example.test/a.pdf"}])
    assert len(long_text[0]["text"]) <= server.MAX_LINK_TEXT_CHARS


def test_normalize_links_tolerates_malformed_entries():
    server = _load_server()
    links = server.normalize_links([
        "not-a-dict",
        {"url": "https://example.test/a.pdf"},
        {"text": 123, "url": "https://example.test/b.pdf"},
        {"text": "URLなし"},
        {"text": "URL型違い", "url": 123},
        None,
    ])
    assert links == [
        {"text": "", "url": "https://example.test/a.pdf"},
        {"text": "", "url": "https://example.test/b.pdf"},
    ]
    assert server.normalize_links(None) == []
    assert server.normalize_links("not-a-list") == []


def test_collect_links_reads_anchors_from_page():
    server = _load_server()
    seen = {}

    class FakePage:
        url = "https://example.test/ir"

        def eval_on_selector_all(self, selector, script):
            seen["selector"] = selector
            return [{"text": "決算短信",
                     "url": "https://example.test/a.pdf"}]

    assert server._collect_links(FakePage()) == [
        {"text": "決算短信", "url": "https://example.test/a.pdf"}]
    assert "a[href]" in seen["selector"]


def test_collect_links_failure_returns_empty():
    server = _load_server()

    class BrokenPage:
        url = "https://example.test/ir"

        def eval_on_selector_all(self, selector, script):
            raise RuntimeError("page closed")

    assert server._collect_links(BrokenPage()) == []


def test_link_limits_match_between_sidecar_and_caller():
    server = _load_server()
    assert server.MAX_LINKS == renderer.MAX_LINKS
    assert server.MAX_LINK_TEXT_CHARS == renderer.MAX_LINK_TEXT_CHARS
    assert server.MAX_LINK_URL_CHARS == renderer.MAX_LINK_URL_CHARS
    assert server.MAX_RAW_LINKS == renderer.MAX_RAW_LINKS


# ------------------------------------------------ 呼び出し側（web）

def _install_fake(monkeypatch, payload):
    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None):
            return httpx.Response(
                200, json=payload,
                request=httpx.Request("POST", url))

    monkeypatch.setenv("PAGE_RENDERER_URL", "http://renderer.test")
    monkeypatch.setattr(renderer, "httpx",
                        types.SimpleNamespace(Client=FakeClient))


def test_render_returns_validated_links(monkeypatch):
    _install_fake(monkeypatch, {
        "text": "描画後の本文" * 200,
        "title": "IRニュース",
        "links": [
            {"text": "決算短信", "url": "https://example.test/a.pdf"},
            {"text": "禁止", "url": "https://kabutan.jp/stock"},
            {"text": "非公開", "url": "http://10.0.0.1/a.pdf"},
            {"text": "重複", "url": "https://example.test/a.pdf"},
            {"text": "型違い", "url": None},
            "not-a-dict",
        ],
    })
    text, title, links = renderer.render_page_via_sidecar(
        "https://example.test/ir")
    assert title == "IRニュース"
    assert "描画後の本文" in text
    assert links == [
        {"text": "決算短信", "url": "https://example.test/a.pdf"}]


def test_render_without_links_field_returns_empty(monkeypatch):
    # 旧サイドカー（links なし）でも壊れないこと。
    _install_fake(monkeypatch, {"text": "本文" * 200, "title": "IR"})
    _text, _title, links = renderer.render_page_via_sidecar(
        "https://example.test/ir")
    assert links == []


def test_merge_appends_link_list_to_body():
    merged = renderer.merge_text_and_links(
        "IR一覧の本文",
        [{"text": "決算短信", "url": "https://example.test/a.pdf"},
         {"text": "", "url": "https://example.test/b.pdf"}],
        max_chars=20000)
    assert merged.startswith("IR一覧の本文")
    assert "## ページ内のリンク" in merged
    assert "- 決算短信: https://example.test/a.pdf" in merged
    assert "https://example.test/b.pdf" in merged


def test_merge_without_links_returns_body_as_is():
    assert renderer.merge_text_and_links(
        "本文だけ", [], max_chars=20000) == "本文だけ"


def test_merge_keeps_links_within_max_chars():
    body = "あ" * 30000
    links = [{"text": "決算短信",
              "url": "https://example.test/a.pdf"}]
    merged = renderer.merge_text_and_links(body, links, max_chars=20000)
    assert len(merged) <= 20000
    assert "https://example.test/a.pdf" in merged
    assert "切り取りました" in merged


def test_merge_caps_appendix_and_notes_omission():
    links = [{"text": f"資料{i}" + "あ" * 180,
              "url": f"https://example.test/{i}/" + "a" * 900}
             for i in range(100)]
    merged = renderer.merge_text_and_links(
        "本文", links, max_chars=20000)
    assert len(merged) <= 20000
    assert "省略" in merged
    assert "https://example.test/0/" in merged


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
    monkeypatch.setattr(
        ai_tools, "getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])


def test_web_fetch_fallback_exposes_links_to_model(monkeypatch):
    _install_fetch(
        monkeypatch, "<html><title>IR</title><body>短い</body></html>")
    monkeypatch.setattr(ai_tools, "_renderer_enabled", lambda: True)
    monkeypatch.setattr(
        ai_tools, "_render_page_via_sidecar",
        lambda url: ("描画後のIR一覧" * 100, "IRニュース",
                     [{"text": "決算短信",
                       "url": "https://example.test/a.pdf"}]))
    fetched = ai_tools._fetch_text_and_title("https://example.test/ir")
    assert fetched.conversion_route == "rendered"
    assert "## ページ内のリンク" in fetched[0]
    assert "- 決算短信: https://example.test/a.pdf" in fetched[0]
    assert len(fetched[0]) <= ai_tools.MAX_FETCH_CHARS


def test_validated_links_drops_unsafe_and_truncates_text():
    links = renderer._validated_links([
        {"text": "空白", "url": "https://example.test/a b.pdf"},
        {"text": "制御文字", "url": "https://example.test/\x01a.pdf"},
        {"text": "JS", "url": "javascript:void(0)"},
        {"text": "認証情報", "url": "https://user@example.test/a.pdf"},
        {"text": "ホストなし", "url": "https:///a.pdf"},
        {"text": "長すぎるURL",
         "url": "https://example.test/" + "a" * 2000},
        {"text": "あ" * 500, "url": "https://example.test/long.pdf"},
        {"text": "公開IP", "url": "https://93.184.216.34/a.pdf"},
    ])
    assert [link["url"] for link in links] == [
        "https://example.test/long.pdf",
        "https://93.184.216.34/a.pdf",
    ]
    assert len(links[0]["text"]) <= renderer.MAX_LINK_TEXT_CHARS
    assert renderer._validated_links(None) == []
    assert renderer._validated_links({"url": "https://example.test"}) == []


def test_malformed_link_urls_are_dropped_not_raised():
    server = _load_server()
    raw = [
        {"text": "壊れたIPv6", "url": "https://[::1/a.pdf"},
        {"text": "範囲外ポート", "url": "https://example.test:99999/a.pdf"},
        {"text": "正常", "url": "https://example.test/ok.pdf"},
    ]
    expected = [{"text": "正常", "url": "https://example.test/ok.pdf"}]
    assert server.normalize_links(raw) == expected
    assert renderer._validated_links(raw) == expected
