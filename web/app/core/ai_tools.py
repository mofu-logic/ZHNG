"""AI相談のアプリ内蔵ツール
（web_search / web_fetch / read_result / calculate）。

OpenAI 標準 tools 形式でモデルに提供するツールの実装を置く。
検索は ddgs、本文抽出は trafilatura に任せ、自作のパーサは持たない。
web_fetch は SSRF 対策として http/https のみを許可し、名前解決後の
IP を取得前とリダイレクト先で判定する。取得結果が PDF の場合は、
取得済みバイト列だけを変換専用サイドカー（ai_pdf_sidecar）へ渡して
Markdown 化し、失敗・空結果時は trafilatura の従来経路へ
フォールバックする。本文・検索結果の内容はログに含めない。
"""
import ipaddress
import json
import re
import socket
import time
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from ddgs import DDGS

from app.core.ai_calculator import evaluate_expression
from app.core.ai_pdf_sidecar import (
    ROUTE_DEDUPED, ROUTE_PDF_FALLBACK, ROUTE_PDF_SIDECAR,
    ROUTE_TRAFILATURA,
    convert_pdf_via_sidecar as _convert_pdf_via_sidecar,
    is_pdf_response)
from app.core.ai_tool_results import (
    find_result_by_url, format_card, format_chunk, get_result,
    save_result)
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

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
            "description": (
                "WebページやPDFを取得し、本文テキストを返す"
                "（PDFはMarkdownへ変換される）。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "取得するURL"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_result",
            "description": (
                "web_fetch で保存された取得結果の本文を、"
                "読み取り位置を指定して分割して読み取る。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "result_id": {
                        "type": "integer",
                        "description": "参照カードに示された結果ID"},
                    "offset": {
                        "type": "integer",
                        "description": "読み取り開始位置（0始まり）"},
                },
                "required": ["result_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": (
                "計算式を安全に計算し、結果を返す。四則演算・括弧・"
                "べき乗と sqrt / abs / min / max / pow の数学関数が"
                "使える。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "計算式",
                    },
                },
                "required": ["expression"],
            },
        },
    },
]

# 最終フェーズ（通常のツール往復上限の到達後）に渡す定義。
# 定義の正は TOOL_DEFINITIONS の1か所だけに保ち、ここでは
# calculate の定義だけを選び出す。
CALCULATE_TOOL_DEFINITIONS = [
    definition for definition in TOOL_DEFINITIONS
    if definition["function"]["name"] == "calculate"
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


def _extract_title(html, url):
    """trafilatura のメタデータ／HTML の title からタイトルを引く。"""
    try:
        metadata = trafilatura.extract_metadata(html)
        title = str(getattr(metadata, "title", "") or "").strip()
        if metadata and title:
            return title
    except Exception:
        pass
    match = re.search(r"<title[^>]*>(.*?)</title>", html or "",
                      re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else ""


class _FetchResult(tuple):
    """(本文, タイトル) に変換経路を添えた取得結果。

    既存の2要素 unpack と差し替え可能な境界を保つため tuple の
    ままにし、ログで変換経路を判別するための conversion_route
    だけを属性で持つ。
    """

    # __slots__ は付けない。tuple のサブクラスに非空の
    # __slots__ を付けると Python 3.15 未満（CI の Python）で
    # クラス定義自体が TypeError になるため。
    def __new__(cls, text, title, conversion_route):
        self = super().__new__(cls, (text, title))
        self.conversion_route = conversion_route
        return self


def _conversion_route(fetched):
    """取得結果の変換経路。属性の無い差し替え結果は従来経路とみなす。"""
    return getattr(fetched, "conversion_route", ROUTE_TRAFILATURA)


def _trafilatura_result(html, url, conversion_route):
    """従来抽出（trafilatura）の結果を変換経路付きで返す。"""
    text = _extract_text(html, url)
    if not text:
        raise RuntimeError("取得できませんでした: 本文を抽出できませんでした")
    return _FetchResult(
        text, _extract_title(html, url), conversion_route)


def _markdown_title(markdown):
    """変換した Markdown の先頭行からタイトル候補を引く。"""
    for line in markdown.splitlines():
        title = line.strip().lstrip("#").strip()
        if title and not title.startswith("|"):
            return title
    return ""


def _convert_pdf_or_fallback(content, html, url):
    """PDF をサイドカー変換し、失敗・空結果時は従来経路へ落とす。

    サイドカー呼び出しはモジュールグローバル
    ``_convert_pdf_via_sidecar`` 経由とし、差し替え可能な境界に
    する。相談を止めないため、変換の失敗はここで吸収する。
    """
    try:
        markdown = _convert_pdf_via_sidecar(content)
    except Exception as e:
        markdown = ""
        reason = f"{e.__class__.__name__}: {e}"
    else:
        reason = ("" if markdown and markdown.strip()
                  else "変換結果が空でした")
    if markdown and markdown.strip():
        return _FetchResult(
            markdown, _markdown_title(markdown), ROUTE_PDF_SIDECAR)
    # フォールバックの理由（停止・タイムアウト・エラー応答・空結果
    # の区別）を残す。本文・PDF内容は含めない。
    emit_event("ai_tool.web_fetch.pdf_sidecar_failed",
               severity="WARNING", success=False, reason=reason,
               conversion_route=ROUTE_PDF_FALLBACK)
    return _trafilatura_result(html, url, ROUTE_PDF_FALLBACK)


def _fetch_text_and_title(url):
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
    if response.status_code in REDIRECT_STATUSES:
        raise RuntimeError("取得できませんでした: リダイレクトが多すぎます")
    html = response.text
    content = getattr(response, "content", b"") or b""
    if is_pdf_response(
            current, response.headers.get("Content-Type"), content):
        return _convert_pdf_or_fallback(content, html, current)
    return _trafilatura_result(html, current, ROUTE_TRAFILATURA)


def _truncate_fetch_text(text):
    if len(text) > MAX_FETCH_CHARS:
        return (text[:MAX_FETCH_CHARS]
                + "\n（以下省略：本文が長いため20,000字で切り取りました）")
    return text


def web_fetch(url):
    text, _title = _fetch_text_and_title(url)
    return _truncate_fetch_text(text)


def _web_fetch_with_route(url, extra_attrs):
    """web_fetch を実行し、変換経路をログ属性用に控える。"""
    fetched = _fetch_text_and_title(url)
    extra_attrs["conversion_route"] = _conversion_route(fetched)
    return _truncate_fetch_text(fetched[0])


def _run_tool(name, arg_key, arg_value, func, consultation_id,
              attempts=None, extra_attrs=None):
    """1ツールを実行し、成否をイベントに記録して結果文字列を返す。"""

    def _extra():
        # attempts / extra_attrs は実行中に更新されるため、
        # 記録する時点で読み直す
        extra = {}
        if attempts is not None:
            extra["attempts"] = attempts["count"]
        if extra_attrs:
            extra.update(extra_attrs)
        return extra

    try:
        result = func(arg_value)
    except Exception as e:
        reason = f"{e.__class__.__name__}: {e}"
        emit_event(f"ai_tool.{name}", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason, **_extra(), **{arg_key: arg_value})
        return f"エラー: {name} の実行に失敗しました: {reason}"
    emit_event(f"ai_tool.{name}", consultation_id=consultation_id,
               success=True, result_chars=len(result), **_extra(),
               **{arg_key: arg_value})
    return result


def _run_web_fetch_saved(url, consultation_id):
    """web_fetch を実行し、本文を保存して参照カードだけを返す。

    同一相談内で同じURL（完全一致）の保存済み結果があれば、
    再取得せず保存済みカードを返す（Issue #410）。取得に失敗した
    URLは保存されていないため、再試行は従来どおり可能である。
    ログでは属性 deduped（真=重複排除で返した）と
    conversion_route（変換経路）で判別できる。
    """
    url_text = str(url)
    deduped = False
    conversion_route = ROUTE_DEDUPED
    try:
        existing = find_result_by_url(consultation_id, url_text)
        if existing is not None:
            result_id = int(existing["id"])
            title = existing["title"]
            saved = existing["content"] or ""
            deduped = True
        else:
            fetched = _fetch_text_and_title(url)
            text, title = fetched
            conversion_route = _conversion_route(fetched)
            # 保存内容と参照カードの両方から制御文字を消すため、
            # 切り取り・保存・カード生成の前に除去する（#415）。
            title = strip_control_chars(title)
            saved = strip_control_chars(text)[:MAX_FETCH_CHARS]
            result_id = save_result(
                consultation_id, url_text, title, saved)
    except Exception as e:
        reason = f"{e.__class__.__name__}: {e}"
        emit_event("ai_tool.web_fetch", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason, url=url)
        return f"エラー: web_fetch の実行に失敗しました: {reason}"
    card = format_card(result_id, url_text, title, saved)
    emit_event("ai_tool.web_fetch", consultation_id=consultation_id,
               success=True, result_chars=len(card), url=url,
               result_id=result_id, deduped=deduped,
               conversion_route=conversion_route)
    return card


def _to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _run_read_result(args, consultation_id):
    """保存済み結果を相談スコープ内で分割読み取りする。"""
    result_id = _to_int(args.get("result_id"))
    offset = _to_int(args.get("offset"), 0)
    row = (get_result(consultation_id, result_id)
           if result_id is not None else None)
    if row is None:
        reason = "指定された結果が見つかりません"
        emit_event("ai_tool.read_result", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason, result_id=result_id, offset=offset,
                   result_chars=0)
        return (f"エラー: read_result の実行に失敗しました: {reason}"
                f"（result_id: {result_id}）")
    result = format_chunk(row, offset)
    emit_event("ai_tool.read_result", consultation_id=consultation_id,
               success=True, result_id=int(row["id"]), offset=offset,
               result_chars=len(result))
    return result


def _run_calculate(args, consultation_id, phase=None):
    """calculate を実行し、式・成否・理由・結果をイベントに記録する。

    phase が渡された場合はログ属性 phase（"normal"／"final"）に
    記録し、最終フェーズの呼び出しかを判別できるようにする。
    既存属性はそのまま保つ。
    """
    expression = args.get("expression", "")
    phase_attrs = {"phase": phase} if phase is not None else {}
    try:
        result = evaluate_expression(expression)
    except Exception as e:
        reason = f"{e.__class__.__name__}: {e}"
        emit_event("ai_tool.calculate", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason, expression=expression, **phase_attrs)
        return f"エラー: calculate の実行に失敗しました: {reason}"
    emit_event("ai_tool.calculate", consultation_id=consultation_id,
               success=True, result=result, expression=expression,
               **phase_attrs)
    return result


def execute_tool(name, arguments, consultation_id=None, phase=None):
    """ツールを実行し、結果文字列を返す。失敗も文字列でモデルへ返す。

    phase は実行フェーズ（"normal"／"final"）で、calculate の
    ログ判別にだけ使う。
    """
    args = arguments or {}
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except Exception:
            args = {}
    if name == "web_search":
        attempts = {"count": 1}
        return _run_tool(
            name, "query", args.get("query", ""),
            lambda q: _web_search_impl(q, attempts),
            consultation_id, attempts=attempts)
    if name == "web_fetch":
        if consultation_id is None:
            extra_attrs = {}
            return _run_tool(
                name, "url", args.get("url", ""),
                lambda u: _web_fetch_with_route(u, extra_attrs),
                consultation_id, extra_attrs=extra_attrs)
        return _run_web_fetch_saved(args.get("url", ""), consultation_id)
    if name == "read_result":
        return _run_read_result(args, consultation_id)
    if name == "calculate":
        return _run_calculate(args, consultation_id, phase=phase)
    reason = f"不明なツールです: {name}"
    emit_event("ai_tool.unknown", severity="ERROR",
               consultation_id=consultation_id, success=False, reason=reason)
    return f"エラー: {reason}"
