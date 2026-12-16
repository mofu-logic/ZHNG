"""描画取得サイドカー（Issue #491）。

ヘッドレスブラウザ（Playwright Chromium）でURLを開き、JS描画後の
本文テキストとタイトルを返す。動的表示のIR一覧など、静的HTMLの
抽出では本文が取れないページ向け。呼び出しは web の web_fetch
フォールバックからだけを想定し、ポートは公開しない。

内部API:
- ``GET /healthz``: 生存確認。
- ``POST /render``: JSON ``{"url": ...}`` を受け取り、
  ``{"text": ..., "title": ...}`` を返す。

安全対策: ブラウザが出す全リクエスト（リダイレクト・サブ
リソース含む）を route インターセプトで検証し、規約禁止
ドメインとプライベートIP等への宛先を遮断する。検証は名前解決
結果に対するもので、ブラウザ側の再解決との間にDNSリバインディ
ングの余地は残る（web 側の事前検証と合わせた多層防御とする）。
取得は直列化し、同時実行でリソース上限を超えないようにする。
"""
import ipaddress
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PORT = int(os.environ.get("PORT", "8000"))
NAVIGATION_TIMEOUT_MS = 20000
SETTLE_TIMEOUT_MS = 5000
MAX_TEXT_CHARS = 100000

# 規約で自動取得を禁止するドメイン（サブドメイン含む）。
# 正典は web/app/core/ai_web_fetch_blocklist.py。サイドカーは
# web のコードを持たないためここに写しを持ち、対象を増やすときは
# 両方を更新する（Issue #491）。
BLOCKED_DOMAINS = (
    "irbank.net", "kabutan.jp", "edinetdb.jp", "edinetdb.com",
    "buffett-code.com", "minkabu.jp", "finance.yahoo.co.jp",
    "nikkei.com",
)

_IDNA_LABEL_SEPARATORS = str.maketrans({
    "。": ".", "．": ".", "｡": ".",
})

_render_lock = threading.Lock()


def _is_blocked_domain(host):
    normalized = host.lower().translate(
        _IDNA_LABEL_SEPARATORS).rstrip(".")
    return any(normalized == d or normalized.endswith("." + d)
               for d in BLOCKED_DOMAINS)


def _host_allowed(host):
    """ホストへの取得を許可するか（禁止ドメイン・非公開IPを遮断）。"""
    if not host or _is_blocked_domain(host):
        return False
    return _resolve_allowed(host)


def _resolve_allowed(host):
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, 443, 0, socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            return False
        ips = []
        for info in infos or []:
            sockaddr = info[4] if len(info) > 4 else None
            if sockaddr:
                try:
                    ips.append(ipaddress.ip_address(str(sockaddr[0])))
                except ValueError:
                    return False
        if not ips:
            return False
    # is_global で判定する。is_private 等の列挙では CGNAT帯
    # （100.64.0.0/10）などが漏れるため。
    return all(ip.is_global for ip in ips)


def url_allowed(url):
    parsed = urlparse(str(url))
    if parsed.scheme not in ("http", "https"):
        return False
    return _host_allowed(parsed.hostname or "")


def render(url):
    """描画後の (本文, タイトル) を返す。失敗時は例外。"""
    if not url_allowed(url):
        raise ValueError("取得が拒否されました: 許可されていない宛先です")
    from playwright.sync_api import sync_playwright

    if not _render_lock.acquire(blocking=False):
        raise RuntimeError("busy")
    try:
        return _render_locked(url, sync_playwright)
    finally:
        _render_lock.release()


def _render_locked(url, sync_playwright):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            args=["--no-sandbox", "--disable-dev-shm-usage",
                  "--disable-webrtc"])
        try:
            # context 単位で route を張り、popup 先のページにも
            # 検証を効かせる。Service Worker・ダウンロード・
            # WebSocket は遮断する。
            context = browser.new_context(
                service_workers="block", accept_downloads=False)
            context.route("**/*", _route_handler)
            context.route_web_socket("**/*", lambda ws: ws.close())
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded",
                      timeout=NAVIGATION_TIMEOUT_MS)
            try:
                page.wait_for_load_state(
                    "networkidle", timeout=SETTLE_TIMEOUT_MS)
            except Exception:
                # 常時通信するページでは networkidle にならない。
                # 描画済み本文をそのまま使う。
                pass
            title = page.title()
            text = page.inner_text("body", timeout=10000)
        finally:
            browser.close()
    return (text or "")[:MAX_TEXT_CHARS], title or ""


def _route_handler(route):
    if url_allowed(route.request.url):
        route.continue_()
    else:
        route.abort()


class Handler(BaseHTTPRequestHandler):
    server_version = "page-renderer/1.0"

    def log_message(self, format, *args):
        # URL・本文は記録しない。メソッドとパスだけ残す。
        print(f"{self.command} {self.path}", flush=True)

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/render":
            self._send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 8192:
                raise ValueError("invalid length")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("invalid payload")
            url = str(payload.get("url") or "")
        except (ValueError, TypeError):
            self._send_json(400, {"error": "invalid request"})
            return
        try:
            text, title = render(url)
        except ValueError as e:
            self._send_json(403, {"error": str(e)})
            return
        except RuntimeError as e:
            if str(e) == "busy":
                self._send_json(429, {"error": "busy"})
            else:
                print(f"render failed: {e.__class__.__name__}",
                      flush=True)
                self._send_json(502, {"error": "render failed"})
        except Exception as e:
            print(f"render failed: {e.__class__.__name__}", flush=True)
            self._send_json(502, {"error": "render failed"})
            return
        if not text.strip():
            self._send_json(502, {"error": "empty result"})
            return
        self._send_json(200, {"text": text, "title": title})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
