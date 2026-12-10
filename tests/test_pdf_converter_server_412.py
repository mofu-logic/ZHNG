"""Issue #412: PDF変換サイドカー（pdf-converter/server.py）の単体テスト。

レビュー所見 R1/R2 の回帰防止。web のテスト環境には MarkItDown が
無いため、markitdown モジュールをフェイクに差し替えて server.py を
読み込み、次の振る舞いを固定する。

- 非PDF（HTML・プレーンテキスト等）は変換器へ渡さずエラーにする
  （HTML変換の MarkItDown 化は範囲外。呼び出し側が従来経路へ
  フォールバックする）。
- 変換器は PdfConverter のみに限定する（汎用コンバータへ落ちて
  破損PDFの生バイト列等が「成功」として返らないこと）。
- 破損PDF（変換器が例外を送出）は 422 になり、理由（例外の型）が
  サーバのログに残る。本文はログに含めない。

実 MarkItDown での振る舞い（HTML・破損PDFが実際にエラーになる
こと、正常PDFが変換できること）は、実イメージを使った実物確認で
担保する（結果ファイルに記録）。
"""
import http.client
import importlib.util
import sys
import threading
import types
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

SERVER_PATH = (
    Path(__file__).resolve().parent.parent / "pdf-converter" / "server.py")


class _FakePdfConverter:
    pass


class _FakeStreamInfo:
    def __init__(self, extension=None, mimetype=None):
        self.extension = extension
        self.mimetype = mimetype


class _FakeMarkItDown:
    """PdfConverter のみの変換器を模すフェイク。

    実物では PdfConverter が解析できない入力で例外を送出する。
    ここでは VALID マーカーを含む入力だけ変換成功とし、それ以外は
    例外にする。生成引数と登録された変換器を記録する。
    """

    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.registered = []
        self.convert_calls = []
        _FakeMarkItDown.instances.append(self)

    def register_converter(self, converter):
        self.registered.append(converter)

    def convert_stream(self, stream, stream_info=None):
        content = stream.read()
        self.convert_calls.append(content)
        if b"EMPTY-RESULT" in content:
            return types.SimpleNamespace(markdown="  \n")
        if b"VALID-PDF" not in content:
            raise RuntimeError("pdf parse error XYZ")
        return types.SimpleNamespace(markdown="# 変換結果\n\n本文")


@pytest.fixture()
def server(monkeypatch):
    _FakeMarkItDown.instances = []
    fake_markitdown = types.ModuleType("markitdown")
    fake_markitdown.MarkItDown = _FakeMarkItDown
    fake_markitdown.StreamInfo = _FakeStreamInfo
    fake_converters = types.ModuleType("markitdown.converters")
    fake_converters.PdfConverter = _FakePdfConverter
    fake_markitdown.converters = fake_converters
    monkeypatch.setitem(sys.modules, "markitdown", fake_markitdown)
    monkeypatch.setitem(
        sys.modules, "markitdown.converters", fake_converters)
    spec = importlib.util.spec_from_file_location(
        "pdf_converter_server_412", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _post(server, body):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection(
            "127.0.0.1", httpd.server_address[1], timeout=5)
        conn.request("POST", "/convert", body=body)
        response = conn.getresponse()
        return response.status, response.read().decode("utf-8")
    finally:
        httpd.shutdown()
        httpd.server_close()


# ------------------------------------------------------------ R1: 非PDF

@pytest.mark.parametrize("body", [
    b"<html><body><h1>HTML\xe6\x9c\xac\xe6\x96\x87</h1></body></html>",
    "ただのテキストです".encode("utf-8"),
    b"{\"error\": \"login required\"}",
])
def test_non_pdf_is_rejected_without_conversion(server, body):
    with pytest.raises(ValueError):
        server.convert_pdf(body)
    # 変換器そのものが生成・呼び出しされていない
    assert _FakeMarkItDown.instances == []


def test_non_pdf_post_returns_422(server):
    status, _ = _post(
        server, b"<html><body><h1>login</h1></body></html>")
    assert status == 422


def test_pdf_magic_within_leading_junk_is_accepted(server):
    # PDF仕様上 %PDF- の前にゴミが付く場合があるため、先頭付近の
    # マジックバイトは許容する
    body = b"\n" * 100 + b"%PDF-1.7 VALID-PDF"
    assert server.convert_pdf(body) == "# 変換結果\n\n本文"


# ---------------------------------------------- R1: PdfConverter のみに限定

def test_converter_is_limited_to_pdf_converter(server):
    server.convert_pdf(b"%PDF-1.7 VALID-PDF")
    assert len(_FakeMarkItDown.instances) == 1
    instance = _FakeMarkItDown.instances[0]
    # 汎用コンバータ（HTML・プレーンテキスト等）を有効化しない
    assert instance.kwargs.get("enable_builtins") is False
    assert instance.kwargs.get("enable_plugins") is False
    assert len(instance.registered) == 1
    assert isinstance(instance.registered[0], _FakePdfConverter)


def test_broken_pdf_post_returns_422(server):
    status, _ = _post(server, b"%PDF-1.7 garbage not really pdf")
    assert status == 422


def test_valid_pdf_post_returns_markdown(server):
    status, body = _post(server, b"%PDF-1.7 VALID-PDF")
    assert status == 200
    assert body == "# 変換結果\n\n本文"


# ------------------------------------------------- R2: 失敗理由のログ

def test_conversion_failure_reason_is_logged(server, capsys):
    status, _ = _post(server, b"%PDF-1.7 garbage not really pdf")
    assert status == 422
    out = capsys.readouterr().out
    # 例外の型が残る。本文（入力バイト列）は含めない
    assert "RuntimeError" in out
    assert "garbage" not in out


def test_non_pdf_failure_reason_is_logged(server, capsys):
    status, _ = _post(server, b"<html><body>login</body></html>")
    assert status == 422
    out = capsys.readouterr().out
    assert "ValueError" in out
    assert "login" not in out


def test_empty_result_reason_is_logged(server, capsys):
    status, _ = _post(server, b"%PDF-1.7 EMPTY-RESULT")
    assert status == 422
    out = capsys.readouterr().out
    assert "empty" in out
