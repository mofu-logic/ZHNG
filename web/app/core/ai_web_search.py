"""AI相談の web_search ツールの実装（Issue #420 で ai_tools から分割）。

検索は ddgs に任せる。DDGS クラスとタイムアウトは呼び出し側
（ai_tools、差し替え境界）から受け取る。検索結果の内容は
ログに含めない。
"""
import time

MAX_SEARCH_RESULTS = 8
SEARCH_RETRY_DELAY_SECONDS = 1
SEARCH_MAX_ATTEMPTS = 2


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


def _web_search_impl(query, attempts=None, *, ddgs_cls,
                     timeout_seconds):
    if not query or not str(query).strip():
        raise ValueError("検索クエリが空です")
    for attempt in range(1, SEARCH_MAX_ATTEMPTS + 1):
        if attempts is not None:
            attempts["count"] = attempt
        try:
            with ddgs_cls(timeout=timeout_seconds) as ddgs:
                results = ddgs.text(
                    str(query), max_results=MAX_SEARCH_RESULTS,
                    region="jp-jp")
            return _format_search_results(results)
        except Exception:
            if attempt >= SEARCH_MAX_ATTEMPTS:
                raise
            time.sleep(SEARCH_RETRY_DELAY_SECONDS)

