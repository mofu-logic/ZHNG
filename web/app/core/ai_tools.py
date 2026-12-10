"""AI相談のアプリ内蔵ツール（web_search / web_fetch）。

OpenAI 標準 tools 形式でモデルに提供するツールの実装を置く。
検索は ddgs、本文抽出は trafilatura に任せ、自作のパーサは持たない。
web_fetch は SSRF 対策として http/https のみを許可し、名前解決後の
IP を取得前とリダイレクト先で判定する。本文・検索結果の内容は
ログに含めない。
"""
import ipaddress
import json
import socket
import time
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from ddgs import DDGS

from app.observability import emit_event

getaddrinfo = socket.getaddrinfo

TOOL_TIMEOUT_SECONDS = 30
MAX_SEARCH_RESULTS = 8
SEARCH_RETRY_DELAY_SECONDS = 1
SEARCH_MAX_ATTEMPTS = 2
MAX_FETCH_CHARS = 20000
MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Webを検索し、タイトル・URL・スニペットのリストを返す。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "検索クエリ"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "Webページを取得し、本文テキストを返す。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "取得するURL"},
                },
                "required": ["url"],
            },
        },
    },
]


def _format_search_results(results):
    lines = []
    for i, item in enumerate(list(results or [])[:MAX_SEARCH_RESULTS], 1):
        if not isinstance(item, dict):
            lines.append(f"{i}. {item}")
            continue
        title = item.get("title") or ""
        url = item.get("href") or item.get("url") or item.get("link") or ""
        body = item.get("body") or item.get("snippet") or item.get("description") or ""
        lines.append(f"{i}. {title}\nURL: {url}\n{body}")
    return "\n\n".join(lines) if lines else "検索結果がありませんでした"


def _web_search_impl(query, attempts=None):
    if not query or not str(query).strip():
        raise ValueError("検索クエリが空です")
    for attempt in range(1, SEARCH_MAX_ATTEMPTS + 1):
        if attempts is not None:
            attempts["count"] = attempt
        try:
            with DDGS(timeout=TOOL_TIMEOUT_SECONDS) as ddgs:
                results = ddgs.text(
                    str(query), max_results=MAX_SEARCH_RESULTS,
                    region="jp-jp")
            return _format_search_results(results)
        except Exception:
            if attempt >= SEARCH_MAX_ATTEMPTS:
                raise
            time.sleep(SEARCH_RETRY_DELAY_SECONDS)


def web_search(query):
    return _web_search_impl(query)


def _validate_public_url(url):
    parsed = urlparse(str(url))
    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            "取得が拒否されました: http/https のURLのみ許可されています")
    host = parsed.hostname
    if not host:
        raise ValueError("取得が拒否されました: URLにホストがありません")
    try:
        ips = [str(ipaddress.ip_address(host))]
    except ValueError:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        ips = []
        for info in infos or []:
            sockaddr = info[4] if len(info) > 4 else None
            if sockaddr:
                ips.append(str(sockaddr[0]))
        if not ips:
            raise ValueError(
                "取得が拒否されました: 名前解決に失敗しました")
    for ip_text in ips:
        ip = ipaddress.ip_address(ip_text)
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise ValueError(
                "取得が拒否されました: プライベートIPなど"
                "許可されていない宛先です")
    return str(url)


def _extract_text(html, url):
    text = trafilatura.extract(html, url=url)
    if text:
        return text
    # 抽出できない場合はタグを取り除いたテキストで代替する
    try:
        from bs4 import BeautifulSoup

        return BeautifulSoup(html, "html.parser").get_text("\n").strip()
    except Exception:
        return ""


def web_fetch(url):
    current = _validate_public_url(url)
    response = None
    for _ in range(MAX_REDIRECTS + 1):
        with httpx.Client(timeout=TOOL_TIMEOUT_SECONDS,
                          follow_redirects=False) as client:
            response = client.get(
                current, headers={"User-Agent": "stock-app-ai-tool/1.0"})
        if response.status_code in REDIRECT_STATUSES:
            location = response.headers.get("Location") or response.headers.get("location")
            if not location:
                break
            current = _validate_public_url(urljoin(current, location))
            continue
        break
    else:
        raise RuntimeError("取得できませんでした: リダイレクトが多すぎます")
    if response is None:
        raise RuntimeError("取得できませんでした")
    if response.status_code >= 400:
        raise RuntimeError(f"取得できませんでした: HTTP {response.status_code}")
    # リダイレクト応答が最後に残った場合も取得失敗として扱う
    if response.status_code in REDIRECT_STATUSES:
        raise RuntimeError("取得できませんでした: リダイレクトが多すぎます")
    html = response.text
    text = _extract_text(html, current)
    if not text:
        raise RuntimeError("取得できませんでした: 本文を抽出できませんでした")
    if len(text) > MAX_FETCH_CHARS:
        text = (text[:MAX_FETCH_CHARS]
                + "\n（以下省略：本文が長いため20,000字で切り取りました）")
    return text


def _run_tool(name, arg_key, arg_value, func, consultation_id,
              attempts=None):
    """1ツールを実行し、成否をイベントに記録して結果文字列を返す。"""
    extra = {}
    if attempts is not None:
        extra["attempts"] = attempts.get("count", 1)
    try:
        result = func(arg_value)
    except Exception as e:
        if attempts is not None:
            extra["attempts"] = attempts.get("count", 1)
        reason = f"{e.__class__.__name__}: {e}"
        emit_event(f"ai_tool.{name}", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason, **extra, **{arg_key: arg_value})
        return f"エラー: {name} の実行に失敗しました: {reason}"
    if attempts is not None:
        extra["attempts"] = attempts.get("count", 1)
    emit_event(f"ai_tool.{name}", consultation_id=consultation_id,
               success=True, **extra, **{arg_key: arg_value})
    return result


def execute_tool(name, arguments, consultation_id=None):
    """ツールを実行し、結果文字列を返す。失敗も文字列でモデルへ返す。"""
    args = arguments or {}
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except Exception:
            args = {}
    if name == "web_search":
        attempts = {}
        return _run_tool(
            name, "query", args.get("query", ""),
            lambda q: _web_search_impl(q, attempts),
            consultation_id, attempts=attempts)
    if name == "web_fetch":
        return _run_tool(name, "url", args.get("url", ""), web_fetch,
                         consultation_id)
    reason = f"不明なツールです: {name}"
    emit_event("ai_tool.unknown", severity="ERROR",
               consultation_id=consultation_id, success=False, reason=reason)
    return f"エラー: {reason}"
