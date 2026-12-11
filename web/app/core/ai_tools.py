"""AI相談のアプリ内蔵ツール
（web_search / web_fetch / read_result / get_jgb_10y_yield /
calculate）。

関心事ごとの実体は分割先モジュールに置く（Issue #420）。
- ツール定義: core/ai_tool_definitions.py
- web_search の実装: core/ai_web_search.py
- HTML／Markdown からの抽出: core/ai_html_extract.py
- 実行ランナーと成否ログ: core/ai_tool_runners.py
- 取得結果の保存: core/ai_tool_results.py
- PDF変換サイドカー: core/ai_pdf_sidecar.py
- 日本国債10年利回りの取得: core/ai_jgb_yield.py

このモジュールは web_fetch の取得経路（SSRF対策・リダイレクト・
PDFフォールバック・保存付き実行）と execute_tool のディスパッチを
持ち、分割先の名前を再エクスポートして従来の import 経路を保つ。
テストが差し替える境界（DDGS／httpx／getaddrinfo／emit_event／
_fetch_text_and_title／_extract_text／_trafilatura_result／
_convert_pdf_via_sidecar と、検索上限などの定数）はここに置き、
分割先へは呼び出し時点でこのモジュールの名前を渡す。注入が
必要な分割先の関数は、分割前の署名のラッパーをここに置いて
旧来の呼び方を保つ。他モジュールが正の import 名（re／
evaluate_expression／format_chunk／get_result）は名前の
再エクスポートのみで、このモジュール経由の差し替えは
分割先の内部には効かない。web_fetch は SSRF 対策
として http/https のみを許可し、名前解決後の IP を取得前と
リダイレクト先で判定する。本文・検索結果の内容はログに含めない。
"""
import ipaddress
import json
import re as re
import socket
import time as time
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura as trafilatura
from ddgs import DDGS

from app.core.ai_calculator import (
    evaluate_expression as evaluate_expression,
)
from app.core.ai_html_extract import (
    _extract_text,
    _extract_title,
    _markdown_title as _markdown_title,
)
from app.core.ai_jgb_yield import fetch_latest_jgb_10y_yield
from app.core.ai_pdf_sidecar import (
    ROUTE_DEDUPED, ROUTE_PDF_FALLBACK, ROUTE_PDF_SIDECAR,
    ROUTE_TRAFILATURA,
    convert_pdf_via_sidecar as _convert_pdf_via_sidecar,
    is_pdf_response)
from app.core.ai_tool_definitions import (
    CALCULATE_TOOL_DEFINITIONS as CALCULATE_TOOL_DEFINITIONS,
    TOOL_DEFINITIONS as TOOL_DEFINITIONS,
)
from app.core.ai_tool_results import (
    find_result_by_url,
    format_card,
    format_chunk as format_chunk,
    get_result as get_result,
    save_result,
)
from app.core.ai_tool_runners import (
    _run_calculate as _run_calculate_impl,
    _run_read_result as _run_read_result_impl,
    _run_tool as _run_tool_impl,
    _to_int as _to_int,
)
from app.core.ai_web_search import (
    MAX_SEARCH_RESULTS as MAX_SEARCH_RESULTS,
    SEARCH_MAX_ATTEMPTS as SEARCH_MAX_ATTEMPTS,
    SEARCH_RETRY_DELAY_SECONDS as SEARCH_RETRY_DELAY_SECONDS,
    _format_search_results as _format_search_results_impl,
    _web_search_impl as _web_search_impl_impl,
)
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

getaddrinfo = socket.getaddrinfo

TOOL_TIMEOUT_SECONDS = 30
MAX_FETCH_CHARS = 20000
MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)


# 以下は分割前の署名を保つラッパー。実体は ai_web_search /
# ai_tool_runners にあり、差し替え境界（DDGS／emit_event と
# 検索上限などの定数）は呼び出し時点でこのモジュールの
# 名前を渡す。


def _format_search_results(results):
    return _format_search_results_impl(
        results, max_results=MAX_SEARCH_RESULTS)


def _web_search_impl(query, attempts=None):
    return _web_search_impl_impl(
        query, attempts, ddgs_cls=DDGS,
        timeout_seconds=TOOL_TIMEOUT_SECONDS,
        max_results=MAX_SEARCH_RESULTS,
        max_attempts=SEARCH_MAX_ATTEMPTS,
        retry_delay_seconds=SEARCH_RETRY_DELAY_SECONDS)


def _run_tool(name, arg_key, arg_value, func, consultation_id,
              attempts=None, extra_attrs=None):
    return _run_tool_impl(
        name, arg_key, arg_value, func, consultation_id,
        attempts=attempts, extra_attrs=extra_attrs,
        emit_event=emit_event)


def _run_read_result(args, consultation_id):
    return _run_read_result_impl(
        args, consultation_id, emit_event=emit_event)


def _run_calculate(args, consultation_id, phase=None):
    return _run_calculate_impl(
        args, consultation_id, phase=phase, emit_event=emit_event)


def web_search(query):
    """web_search の入口。DDGS はこのモジュールの差し替え境界を使う。"""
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


def _run_jgb_yield(consultation_id):
    """日本国債10年利回りを取得し、成否を記録して文字列で返す。"""
    try:
        result = fetch_latest_jgb_10y_yield()
    except Exception as e:
        reason = f"{e.__class__.__name__}: {e}"
        emit_event("ai_tool.get_jgb_10y_yield", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason)
        return (
            "日本国債10年利回りを取得できませんでした。"
            f"理由: {reason}。"
            "この情報は不足として明示し、推測で補わないでください。")
    reference_date = result["reference_date"].isoformat()
    out = (
        f"日本国債10年利回り: {result['yield_percent']:.3f}%"
        f"（基準日: {reference_date}、"
        f"出典: 財務省「国債金利情報」 {result['source_url']}）")
    emit_event("ai_tool.get_jgb_10y_yield",
               consultation_id=consultation_id, success=True,
               result_chars=len(out), reference_date=reference_date,
               yield_percent=result["yield_percent"],
               source_url=result["source_url"],
               fallback=result["fallback"])
    return out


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
    if name == "get_jgb_10y_yield":
        return _run_jgb_yield(consultation_id)
    if name == "calculate":
        return _run_calculate(args, consultation_id, phase=phase)
    reason = f"不明なツールです: {name}"
    emit_event("ai_tool.unknown", severity="ERROR",
               consultation_id=consultation_id, success=False, reason=reason)
    return f"エラー: {reason}"
