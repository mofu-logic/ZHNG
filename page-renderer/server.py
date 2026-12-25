"""描画取得サイドカー（Issue #491）。

ヘッドレスブラウザ（Playwright Chromium）でURLを開き、JS描画後の
本文テキストとタイトルとページ内リンク一覧を返す。動的表示の
IR一覧など、静的HTMLの抽出では本文が取れないページ向け。
リンク一覧は、一覧から発表資料（PDF等）へたどるために返す
（Issue #359）。どのリンクを開くかの判断はモデルに任せ、ここでは
機械的な収集と制限・除外だけを行う。呼び出しは web の web_fetch
フォールバックからだけを想定し、ポートは公開しない。

内部API:
- ``GET /healthz``: 生存確認。
- ``POST /render``: JSON ``{"url": ..., "user_agent": ...}`` を
  受け取り、``{"text": ..., "title": ..., "links":
  [{"text": ..., "url": ...}]}`` を返す。User-Agent の正は
  web 側の tuning.toml で、ここには写しを持たない
  （Issue #748）。欠落・不正な値は黙ってブラウザ既定値で
  動かさずエラーにする。

安全対策: ブラウザが出す全リクエスト（リダイレクト・サブ
リソース含む）を route インターセプトで検証し、規約禁止
ドメインとプライベートIP等への宛先を遮断する。検証は名前解決
結果に対するもので、ブラウザ側の再解決との間にDNSリバインディ
ングの余地は残る（web 側の事前検証と合わせた多層防御とする）。
取得は直列化し、同時実行でリソース上限を超えないようにする。

リンク一覧は取得対象ではないが、規約禁止ドメイン・非公開IP
（IPリテラル）・http/https 以外のリンクは一覧にも出さない。
モデルがそのまま取得に進めない宛先を候補として渡さないためで
ある。ホスト名の名前解決までは行わない（件数分の解決は遅く、
取得時の検証が最終ゲートになるため）。
"""
import ipaddress
import json
import os
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urldefrag, urlparse

PORT = int(os.environ.get("PORT", "8000"))
NAVIGATION_TIMEOUT_MS = 20000
SETTLE_TIMEOUT_MS = 5000
MAX_TEXT_CHARS = 100000

# リンク一覧の上限。呼び出し側（web/app/core/ai_page_renderer.py）
# にも同じ値の写しがあり、一致はテストで担保する（サイドカーは
# web のコードを持たないため）。件数は、ナビゲーションと一覧を
# 含めても発表資料へたどれる範囲として100件、テキストは見出し
# として読める範囲、URLはクエリ付き資料URLを切らない範囲とする。
# 上限を超えるURLは切り取らず除外する（切れたURLは誤った宛先に
# なるため）。
MAX_LINKS = 100
MAX_LINK_TEXT_CHARS = 200
MAX_LINK_URL_CHARS = 1024
# ページ側から受け取る生リンクの上限（巨大なDOMで応答を
# 膨らませないための資源上限。正規化後の上限は MAX_LINKS）。
MAX_RAW_LINKS = 500
# User-Agent の上限。web 側の検証（app/tuning.py）と同じ値。
MAX_USER_AGENT_CHARS = 1024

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

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_render_lock = threading.Lock()


class RenderHttpError(RuntimeError):
    """対象ページが HTTP エラーを返した（エラーページは成功にしない）。"""

    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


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


def _link_url_allowed(url, base_url):
    """リンク一覧に出してよいURLか（取得はしない）。

    http/https のみ、認証情報なし、規約禁止ドメインと非公開IP
    リテラルを除外する。自ページへのリンクとページ内アンカーは
    たどる先の情報にならないため除外する。
    """
    if not url or len(url) > MAX_LINK_URL_CHARS:
        return False
    if any(ch.isspace() for ch in url) or _CONTROL_CHARS.search(url):
        return False
    try:
        parsed = urlparse(url)
        # 範囲外ポートは .port へのアクセスで例外になる。
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname or ""
    if not host or _is_blocked_domain(host):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        return False
    if base_url and urldefrag(url)[0] == urldefrag(base_url)[0]:
        return False
    return True


def _normalize_link_text(text):
    if not isinstance(text, str):
        return ""
    collapsed = " ".join(_CONTROL_CHARS.sub(" ", text).split())
    if len(collapsed) > MAX_LINK_TEXT_CHARS:
        collapsed = collapsed[:MAX_LINK_TEXT_CHARS - 1] + "…"
    return collapsed


def normalize_links(raw_links, base_url=""):
    """生リンク一覧を制限・除外・重複除去した一覧にする。

    重複はURL完全一致で除去し、最初に現れたものを残す。ただし
    先行する重複のテキストが空で後続にテキストがある場合は、
    後続のテキストで補う（画像リンクと文字リンクが同じ資料を
    指す場合に、読み取れる見出しを失わないため）。
    """
    if not isinstance(raw_links, list):
        return []
    links = []
    by_url = {}
    for raw in raw_links[:MAX_RAW_LINKS]:
        if len(links) >= MAX_LINKS:
            break
        if not isinstance(raw, dict):
            continue
        url = raw.get("url")
        if not isinstance(url, str):
            continue
        url = url.strip()
        if not _link_url_allowed(url, base_url):
            continue
        text = _normalize_link_text(raw.get("text"))
        existing = by_url.get(url)
        if existing is not None:
            if not existing["text"] and text:
                existing["text"] = text
            continue
        link = {"text": text, "url": url}
        by_url[url] = link
        links.append(link)
    return links


# アンカー収集のスクリプト。href はブラウザが解決した絶対URLを
# 使う。テキストは表示テキストを優先し、画像リンク等では
# aria-label・title で補う。
_COLLECT_LINKS_SCRIPT = """els => els.slice(0, %d).map(a => ({
  text: a.innerText || a.getAttribute('aria-label')
        || a.getAttribute('title') || a.textContent || '',
  url: a.href || '',
}))""" % MAX_RAW_LINKS


def _collect_links(page):
    """描画済みページのアンカーを集める。失敗時は空一覧。

    本文が主目的でリンク一覧は補助のため、収集失敗で描画取得
    全体を失敗させない。失敗したことは記録する。
    """
    try:
        raw = page.eval_on_selector_all("a[href]", _COLLECT_LINKS_SCRIPT)
    except Exception as e:
        print(f"link collection failed: {e.__class__.__name__}",
              flush=True)
        return []
    return normalize_links(raw, base_url=getattr(page, "url", "") or "")


def valid_user_agent(value):
    """User-Agent として受け付けてよい値か（web 側の検証と同条件）。"""
    return (isinstance(value, str) and bool(value)
            and value == value.strip()
            and len(value) <= MAX_USER_AGENT_CHARS
            and all(0x20 <= ord(ch) <= 0x7E for ch in value))


def render(url, user_agent):
    """描画後の (本文, タイトル, リンク一覧) を返す。失敗時は例外。"""
    if not url_allowed(url):
        raise ValueError("取得が拒否されました: 許可されていない宛先です")
    from playwright.sync_api import sync_playwright

    if not _render_lock.acquire(blocking=False):
        raise RuntimeError("busy")
    try:
        return _render_locked(url, sync_playwright, user_agent)
    finally:
        _render_lock.release()


def _render_locked(url, sync_playwright, user_agent):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            args=["--no-sandbox", "--disable-dev-shm-usage",
                  "--disable-webrtc"])
        try:
            # context 単位で route を張り、popup 先のページにも
            # 検証を効かせる。Service Worker・ダウンロード・
            # WebSocket は遮断する。
            context = browser.new_context(
                service_workers="block", accept_downloads=False,
                user_agent=user_agent)
            context.route("**/*", _route_handler)
            context.route_web_socket("**/*", lambda ws: ws.close())
            page = context.new_page()
            response = page.goto(url, wait_until="domcontentloaded",
                                 timeout=NAVIGATION_TIMEOUT_MS)
            # メインナビゲーションのHTTPエラー（403等）は、本文が
            # 取れても成功にしない（Issue #739）。サブリソースの
            # エラーは対象にしない。
            if response is not None and response.status >= 400:
                raise RenderHttpError(response.status)
            try:
                page.wait_for_load_state(
                    "networkidle", timeout=SETTLE_TIMEOUT_MS)
            except Exception:
                # 常時通信するページでは networkidle にならない。
                # 描画済み本文をそのまま使う。
                pass
            title = page.title()
            text = page.inner_text("body", timeout=10000)
            links = _collect_links(page)
        finally:
            browser.close()
    return (text or "")[:MAX_TEXT_CHARS], title or "", links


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
            user_agent = payload.get("user_agent")
            if not valid_user_agent(user_agent):
                raise ValueError("invalid user_agent")
        except (ValueError, TypeError):
            self._send_json(400, {"error": "invalid request"})
            return
        try:
            text, title, links = render(url, user_agent)
        except ValueError as e:
            self._send_json(403, {"error": str(e)})
            return
        except RenderHttpError as e:
            # 対象ページのHTTPステータスを呼び出し側へ伝える
            # （403なら403として失敗理由に残すため）。
            self._send_json(502, {"error": f"HTTP {e.status}",
                                  "status": e.status})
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
        self._send_json(200, {"text": text, "title": title,
                              "links": links})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
