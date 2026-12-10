"""PDF変換サイドカー（Issue #412）。

取得済みの PDF バイト列だけを受け取り、MarkItDown で Markdown へ
変換して返す。URL の取得は行わない（取得と SSRF 対策はアプリ側の
責務）。compose の internal ネットワークにだけ参加し、外部へは
アクセスできない構成で動かす前提である。

内部API:
- ``GET /healthz``: 生存確認。``{"status": "ok"}`` を返す。
- ``POST /convert``: 本文に PDF バイト列を受け取り、変換した
  Markdown（text/markdown）を返す。空・上限超過・非PDF・
  変換不能・空結果はエラー応答とし、呼び出し側は従来経路へ
  フォールバックする。変換は PdfConverter のみで行い、HTML等の
  汎用変換はしない。変換失敗の理由（例外の型）はログに残す。
"""
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# MarkItDown の依存 magika が使う onnxruntime は、公式ビルドでは
# テレメトリが既定で有効である（同梱 Privacy.md）。初期化前に
# 無効化する。Dockerfile の ENV でも同じ値を設定し、二重に担保
# する。あわせて compose の internal ネットワークにより、外部
# 送信そのものも機械的に遮断される。
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")

from markitdown import MarkItDown, StreamInfo  # noqa: E402
from markitdown.converters import PdfConverter  # noqa: E402

# 変換対象の上限。これを超える PDF は変換せずエラーとし、
# アプリ側のフォールバックに任せる（メモリ上限の内側で収める）。
MAX_PDF_BYTES = 32 * 1024 * 1024
PORT = int(os.environ.get("PORT", "8000"))

# PDF のマジックバイト。PDF 仕様上、先頭にゴミが付く場合がある
# ため、先頭付近（この範囲内）で探す。見つからない入力は PDF では
# ない（.pdf URL でログイン画面の HTML が返る等）として変換せず
# エラーにし、呼び出し側の従来経路へフォールバックさせる。
PDF_MAGIC = b"%PDF-"
PDF_MAGIC_SEARCH_BYTES = 1024

_converter = None
# 変換は直列化する。並行変換でメモリ上限を超えないためと、
# MarkItDown インスタンスを共有するためである。ヘルスチェックは
# このロックの外で応答する。
_convert_lock = threading.Lock()


def convert_pdf(content):
    """PDF バイト列を Markdown 文字列へ変換する。

    非PDFは ValueError、破損PDF等で変換できない場合は変換器の
    例外をそのまま送出する（呼び出し側でエラー応答にする）。
    """
    if PDF_MAGIC not in content[:PDF_MAGIC_SEARCH_BYTES]:
        raise ValueError("not a pdf")
    global _converter
    with _convert_lock:
        if _converter is None:
            # 変換器は PdfConverter のみに限定する。汎用コンバータ
            # （HTML・プレーンテキスト等）が有効だと、非PDFや
            # 破損PDFが「成功」として返り、フォールバックが
            # 働かなくなる（HTML変換は範囲外）。
            _converter = MarkItDown(
                enable_plugins=False, enable_builtins=False)
            _converter.register_converter(PdfConverter())
        result = _converter.convert_stream(
            io.BytesIO(content),
            stream_info=StreamInfo(
                extension=".pdf", mimetype="application/pdf"))
    return result.markdown or ""


class Handler(BaseHTTPRequestHandler):
    server_version = "pdf-converter/1.0"

    def log_message(self, format, *args):
        # 本文は記録しない。メソッドとパスだけを標準出力へ残す。
        print(f"{self.command} {self.path}", flush=True)

    def _send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status, payload):
        self._send(status, json.dumps(payload).encode("utf-8"),
                   "application/json")

    def do_GET(self):
        if self.path == "/healthz":
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/convert":
            self._send_json(404, {"error": "not found"})
            return
        length = self._content_length()
        if length is None:
            self._send_json(400, {"error": "invalid content length"})
            return
        if length > MAX_PDF_BYTES:
            self._send_json(413, {"error": "pdf too large"})
            return
        content = self.rfile.read(length) if length else b""
        if not content:
            self._send_json(400, {"error": "empty body"})
            return
        try:
            markdown = convert_pdf(content)
        except Exception as e:
            # 失敗の理由として例外の型だけを残す。本文は含めない
            # （例外メッセージに内容の断片が混ざりうるため）。
            print("POST /convert 422 conversion failed: "
                  f"{type(e).__name__}", flush=True)
            self._send_json(422, {"error": "conversion failed"})
            return
        if not markdown.strip():
            print("POST /convert 422 empty conversion result",
                  flush=True)
            self._send_json(422, {"error": "empty conversion result"})
            return
        self._send(200, markdown.encode("utf-8"),
                   "text/markdown; charset=utf-8")

    def _content_length(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return None
        return length if length >= 0 else None


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"pdf-converter listening on {PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
