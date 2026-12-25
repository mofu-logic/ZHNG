"""AI相談 web_fetch の描画取得サイドカー呼び出し（Issue #491）。

動的表示（JS描画）ページは静的HTMLの抽出では一覧本文が取れない
ため、静的抽出が短い場合に限り、ヘッドレスブラウザで描画後の
本文を取得するサイドカー（page-renderer）へフォールバックする。

描画取得では本文に加えてページ内リンク一覧（テキスト＋URL）も
受け取る（Issue #359）。一覧本文だけでは発表資料（PDF等）の
URLが分からず、モデルが次に取得する先を選べないためである。
サイドカー応答では構造化（links）で受け取り、モデルへ渡す
段階で本文末尾へ付記する。モデルが見られるのは web_fetch の
結果テキスト（保存本文）だけであり、構造化のままでは保存・
分割読み取りの既存経路に乗らないためである。付記は保存本文に
含まれるので、参照カード経由でも read_result で読める。

別ツールにせず web_fetch のフォールバックとした理由: 取得経路の
判断はアプリ側で決めるもので、モデルに選ばせると往復が増え、
判断のばらつきも生まれるため（Issue #491）。

接続先は環境変数 PAGE_RENDERER_URL。未設定時は無効（描画取得を
行わない）。テスト・開発環境で意図しない外部取得を出さないため、
既定値では有効化しない。サイドカー停止・失敗・空結果は例外とし、
呼び出し側（ai_tools）が静的抽出結果を保持する。

URLの検証（規約禁止ドメイン・SSRF）は呼び出し側が取得前に行い、
サイドカー側でも全リクエスト（リダイレクト・サブリソース含む）
に同等の検証をかける。リンク一覧についても、サイドカー側の
除外に加えてここで再検証し、規約禁止ドメイン・非公開IP
（IPリテラル）・http/https 以外のリンクをモデルへ渡さない。
"""
import ipaddress
import os
from urllib.parse import urlparse

import httpx

from app.core.ai_web_fetch_blocklist import validate_fetch_not_blocked
from app.tuning import TUNING
from app.text_sanitize import strip_control_chars

# 描画は静的取得より長くかかりうるため別に上限を持つ。
# 値は tuning.toml が正（Issue #740）。
RENDERER_TIMEOUT_SECONDS = TUNING.page_renderer.timeout_seconds
# 描画取得の User-Agent。値は tuning.toml が正で、リクエストで
# サイドカーへ渡す（Issue #748。サイドカー側に写しを持たない）。
RENDERER_USER_AGENT = TUNING.page_renderer.user_agent
# 静的抽出がこの字数未満なら描画取得を試す。動的表示のIR一覧は
# ナビゲーション等の数百字しか取れない実測（Issue #491）に基づく。
RENDER_THRESHOLD_CHARS = 1000

# リンク一覧の上限。サイドカー（page-renderer/server.py）にも
# 同じ値の写しがあり、一致はテストで担保する。
MAX_LINKS = 100
MAX_LINK_TEXT_CHARS = 200
MAX_LINK_URL_CHARS = 1024
# 受け取る生リンクの上限（サイドカー側の資源上限と同値）。
MAX_RAW_LINKS = 500
# 本文末尾へ付記するリンク一覧の字数上限。本文の保存上限
# （ai_tools.MAX_FETCH_CHARS）の中で本文にも十分な字数を残す
# ための上限で、超えた分は件数を明記して省略する。
MAX_LINK_APPENDIX_CHARS = 8000

ROUTE_RENDERED = "rendered"


def renderer_enabled():
    """描画取得が有効か（接続先が設定されているか）。"""
    return bool(os.environ.get("PAGE_RENDERER_URL"))


def needs_render(text):
    """静的抽出結果が描画取得を試すべき短さか。"""
    return len(text or "") < RENDER_THRESHOLD_CHARS


def _validated_links(raw_links):
    """サイドカー応答のリンク一覧を再検証して返す。

    サイドカー側でも除外しているが、モデルへ渡す直前の境界でも
    同じ条件で落とす（サイドカーの写しが古い場合や応答が壊れて
    いる場合に、取得できない宛先を候補として渡さないため）。
    """
    if not isinstance(raw_links, list):
        return []
    links = []
    seen = set()
    for raw in raw_links[:MAX_RAW_LINKS]:
        if len(links) >= MAX_LINKS:
            break
        if not isinstance(raw, dict):
            continue
        url = raw.get("url")
        if not isinstance(url, str):
            continue
        url = url.strip()
        if not _link_url_allowed(url) or url in seen:
            continue
        seen.add(url)
        text = raw.get("text") if isinstance(raw.get("text"), str) else ""
        text = " ".join(strip_control_chars(text).split())
        if len(text) > MAX_LINK_TEXT_CHARS:
            text = text[:MAX_LINK_TEXT_CHARS - 1] + "…"
        links.append({"text": text, "url": url})
    return links


def _link_url_allowed(url):
    if not url or len(url) > MAX_LINK_URL_CHARS:
        return False
    if any(ch.isspace() for ch in url):
        return False
    if strip_control_chars(url) != url:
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
    if not host:
        return False
    try:
        validate_fetch_not_blocked(host)
    except ValueError:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return ip.is_global


def _format_link_appendix(links, max_chars):
    """リンク一覧の付記文字列を作る。上限超過分は件数を残す。"""
    header = "\n\n## ページ内のリンク（描画取得時に収集）\n"
    lines = []
    used = len(header)
    omitted = 0
    for index, link in enumerate(links):
        text = link["text"] or "（テキストなし）"
        line = f"- {text}: {link['url']}"
        # 省略の注記を入れる余地を残して判定する（最後の1件では
        # 注記が要らないため余地を残さない）。
        note = f"\n（ほか{len(links) - index}件のリンクは省略しました）"
        reserve = 0 if index == len(links) - 1 else len(note)
        if used + len(line) + 1 + reserve > max_chars:
            omitted = len(links) - index
            break
        lines.append(line)
        used += len(line) + 1
    appendix = header + "\n".join(lines)
    if omitted:
        appendix += f"\n（ほか{omitted}件のリンクは省略しました）"
    return appendix[:max_chars]


def merge_text_and_links(text, links, max_chars):
    """本文末尾へリンク一覧を付記し、全体を max_chars 以内にする。

    保存上限で付記が切り落とされるとリンク一覧を渡す意味が
    無くなるため、本文と付記が上限を超える場合は本文側を
    切り取り、切り取ったことを明記する。リンクが無い場合は
    本文をそのまま返す（上限の適用は呼び出し側の既存経路）。
    """
    if not links:
        return text
    appendix = _format_link_appendix(
        links, min(MAX_LINK_APPENDIX_CHARS, max_chars))
    if len(text) + len(appendix) <= max_chars:
        return text + appendix
    note = "\n（以下省略：リンク一覧を含めるため本文を切り取りました）"
    body_budget = max(0, max_chars - len(appendix) - len(note))
    return text[:body_budget] + note + appendix


def render_page_via_sidecar(url):
    """サイドカーで描画後の (本文, タイトル, リンク一覧) を取得する。

    無効時・失敗時・空結果では例外を送出する（呼び出し側で
    静的抽出結果へフォールバックする）。リンク一覧が無い応答
    （旧サイドカー）では空一覧として扱う。
    """
    base_url = os.environ.get("PAGE_RENDERER_URL", "").rstrip("/")
    if not base_url:
        raise RuntimeError("描画取得サイドカーが設定されていません")
    # trust_env=False: 内部サービス宛を proxy 設定に従わせない
    # （ai_pdf_sidecar と同じ理由）。
    with httpx.Client(timeout=RENDERER_TIMEOUT_SECONDS,
                      trust_env=False) as client:
        response = client.post(
            f"{base_url}/render",
            json={"url": str(url), "user_agent": RENDERER_USER_AGENT})
    if response.status_code != 200:
        # 対象ページ自体のHTTPエラー（403等）はサイドカーが
        # error にステータスを入れて返すので、理由に含める
        # （Issue #739）。
        detail = ""
        try:
            detail = str(response.json().get("error") or "")
        except Exception:
            detail = ""
        raise RuntimeError(
            "描画取得サイドカーがエラーを返しました: "
            f"HTTP {response.status_code}"
            + (f"（{detail}）" if detail else ""))
    payload = response.json()
    text = payload.get("text") or ""
    if not text.strip():
        raise RuntimeError("描画取得サイドカーの結果が空でした")
    return text, payload.get("title") or "", _validated_links(
        payload.get("links"))
