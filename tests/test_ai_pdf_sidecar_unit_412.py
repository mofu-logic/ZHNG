"""Issue #412: PDF判定とサイドカー呼び出しの単体テスト。

web_fetch 経由の振る舞い（保存・フォールバック・ログ）は
test_ai_pdf_sidecar_412.py が担保する。ここでは、その土台になる
ai_pdf_sidecar モジュール（判定条件、接続先の環境変数、失敗時の
例外）と、変換結果からのタイトル抽出を固定する。
実ネットワークには依存しない。
"""
import types

import httpx
import pytest

import app.core.ai_pdf_sidecar as sidecar
import app.core.ai_tools as ai_tools


# ------------------------------------------------------------ PDF判定

@pytest.mark.parametrize("url,content_type,content,expected", [
    # Content-Type で判定（パラメータ付き・大文字でも可）
    ("https://example.test/report", "application/pdf", b"x", True),
    ("https://example.test/report",
     "Application/PDF; charset=binary", b"x", True),
    # URL拡張子で判定（クエリ付き・大文字でも可）
    ("https://example.test/report.pdf?download=1",
     "application/octet-stream", b"x", True),
    ("https://example.test/REPORT.PDF", "text/html", b"x", True),
    # マジックバイトで判定（Content-Type も拡張子も示さない配信）
    ("https://example.test/download?id=1",
     "application/octet-stream", b"%PDF-1.7\n...", True),
    # 非PDF
    ("https://example.test/article", "text/html; charset=utf-8",
     b"<html></html>", False),
    ("https://example.test/report.pdfx", "text/html", b"x", False),
    ("https://example.test/article", None, b"", False),
    ("https://example.test/article", "", None, False),
])
def test_is_pdf_response(url, content_type, content, expected):
    assert sidecar.is_pdf_response(url, content_type, content) is expected


# ------------------------------------------------------------ 呼び出し

class _FakeSidecarWeb:
    def __init__(self, status=200, text="# 変換結果\n\n本文"):
        self.status = status
        self.text = text
        self.calls = []

    def install(self, monkeypatch):
        web = self

        class FakeClient:
            def __init__(self, *a, **k):
                web.timeout = k.get("timeout")
                web.client_kwargs = k

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, url, content=None, headers=None):
                web.calls.append((url, content, headers))
                return httpx.Response(
                    web.status, text=web.text,
                    request=httpx.Request("POST", url))

        monkeypatch.setattr(
            sidecar, "httpx", types.SimpleNamespace(Client=FakeClient))
        return web


def test_convert_posts_bytes_only_to_env_url(monkeypatch):
    monkeypatch.setenv("PDF_CONVERTER_URL", "http://converter.test:9000/")
    web = _FakeSidecarWeb().install(monkeypatch)

    result = sidecar.convert_pdf_via_sidecar(b"%PDF-bytes")

    assert result == "# 変換結果\n\n本文"
    # URLは渡さず、取得済みバイト列だけを /convert へ送る
    assert web.calls == [(
        "http://converter.test:9000/convert", b"%PDF-bytes",
        {"Content-Type": "application/pdf"})]
    assert web.timeout == sidecar.CONVERTER_TIMEOUT_SECONDS


def test_convert_uses_default_url_without_env(monkeypatch):
    monkeypatch.delenv("PDF_CONVERTER_URL", raising=False)
    web = _FakeSidecarWeb().install(monkeypatch)

    sidecar.convert_pdf_via_sidecar(b"%PDF-bytes")

    assert web.calls[0][0] == "http://pdf-converter:8000/convert"


def test_convert_raises_on_error_status(monkeypatch):
    _FakeSidecarWeb(status=422, text="{}").install(monkeypatch)
    with pytest.raises(RuntimeError, match="HTTP 422"):
        sidecar.convert_pdf_via_sidecar(b"%PDF-bytes")


def test_convert_raises_on_empty_result(monkeypatch):
    _FakeSidecarWeb(text="  \n").install(monkeypatch)
    with pytest.raises(RuntimeError, match="空"):
        sidecar.convert_pdf_via_sidecar(b"%PDF-bytes")


def test_ai_tools_exposes_sidecar_boundary():
    # test_ai_pdf_sidecar_412.py のフェイク境界（差し替え可能な
    # モジュールグローバル）が実在すること
    assert ai_tools._convert_pdf_via_sidecar is (
        sidecar.convert_pdf_via_sidecar)


# ------------------------------------------------------------ タイトル

@pytest.mark.parametrize("markdown,expected", [
    ("# 決算概要\n\n本文", "決算概要"),
    ("\n\n決算短信の題名\n\n| 項目 | 金額 |", "決算短信の題名"),
    ("| 項目 | 金額 |\n| --- | ---: |", ""),
    ("", ""),
    ("  \n\n", ""),
])
def test_markdown_title(markdown, expected):
    assert ai_tools._markdown_title(markdown) == expected


# ------------------------------------------ R3: proxy 環境変数に従わない

def test_convert_does_not_use_proxy_env(monkeypatch):
    # 内部サービス宛の呼び出しが HTTP_PROXY に従うと、PDFバイト列が
    # proxy へ送られ内部経路を外れる。trust_env=False で固定する
    web = _FakeSidecarWeb().install(monkeypatch)

    sidecar.convert_pdf_via_sidecar(b"%PDF-bytes")

    assert web.client_kwargs.get("trust_env") is False


# ------------------------------------ R2: フォールバック理由のログ記録

def _fallback_env(monkeypatch, sidecar_impl):
    events = []
    monkeypatch.setattr(
        ai_tools, "_convert_pdf_via_sidecar", sidecar_impl)
    monkeypatch.setattr(
        ai_tools, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            (event, severity, attrs)))
    monkeypatch.setattr(
        ai_tools, "_trafilatura_result",
        lambda html, url, route: ("fallback text", "title"))
    return events


def test_sidecar_failure_reason_is_logged_on_fallback(monkeypatch):
    def failing(content):
        raise RuntimeError("sidecar down XYZ")

    events = _fallback_env(monkeypatch, failing)

    result = ai_tools._convert_pdf_or_fallback(
        b"%PDF-bytes", "<html></html>", "https://example.test/r.pdf")

    assert result == ("fallback text", "title")
    assert len(events) == 1
    event, severity, attrs = events[0]
    assert severity == "WARNING"
    # 例外の型と要旨（HTTPステータス等）が理由として残る
    assert "RuntimeError" in attrs["reason"]
    assert "sidecar down XYZ" in attrs["reason"]
    assert attrs["conversion_route"] == "pdf_fallback_trafilatura"


def test_sidecar_empty_result_reason_is_logged_on_fallback(monkeypatch):
    events = _fallback_env(monkeypatch, lambda content: "  \n")

    result = ai_tools._convert_pdf_or_fallback(
        b"%PDF-bytes", "<html></html>", "https://example.test/r.pdf")

    assert result == ("fallback text", "title")
    assert len(events) == 1
    _event, severity, attrs = events[0]
    assert severity == "WARNING"
    assert "空" in attrs["reason"]
    assert attrs["conversion_route"] == "pdf_fallback_trafilatura"


def test_sidecar_success_logs_no_failure_event(monkeypatch):
    events = _fallback_env(
        monkeypatch, lambda content: "# 変換結果\n\n本文")

    result = ai_tools._convert_pdf_or_fallback(
        b"%PDF-bytes", "<html></html>", "https://example.test/r.pdf")

    assert result[0] == "# 変換結果\n\n本文"
    assert result.conversion_route == "pdf_sidecar"
    assert events == []
