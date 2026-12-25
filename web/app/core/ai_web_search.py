"""AI相談の web_search ツールの実装（Issue #420 で ai_tools から分割）。

検索は ddgs に任せる。DDGS クラス・タイムアウト・検索上限などの
定数は呼び出し側（ai_tools、差し替え境界）から受け取る
（ファサード経由の定数差し替えを静かに無効にしないため）。
検索結果の内容はログに含めない。
"""
import time

from app.tuning import TUNING

# 値は tuning.toml が正（Issue #740）。ここは従来の名前を保つ写し。
MAX_SEARCH_RESULTS = TUNING.web_search.max_results
SEARCH_RETRY_DELAY_SECONDS = TUNING.web_search.retry_delay_seconds
SEARCH_MAX_ATTEMPTS = TUNING.web_search.max_attempts


def _format_search_results(results, *, max_results):
    lines = []
    for i, item in enumerate(list(results or [])[:max_results], 1):
        if not isinstance(item, dict):
            lines.append(f"{i}. {item}")
            continue
        title = item.get("title") or ""
        url = item.get("href") or item.get("url") or item.get("link") or ""
        body = item.get("body") or item.get("snippet") or item.get("description") or ""
        lines.append(f"{i}. {title}\nURL: {url}\n{body}")
    return "\n\n".join(lines) if lines else "検索結果がありませんでした"


def _web_search_impl(query, attempts=None, *, ddgs_cls,
                     timeout_seconds, max_results, max_attempts,
                     retry_delay_seconds):
    if not query or not str(query).strip():
        raise ValueError("検索クエリが空です")
    for attempt in range(1, max_attempts + 1):
        if attempts is not None:
            attempts["count"] = attempt
        try:
            with ddgs_cls(timeout=timeout_seconds) as ddgs:
                results = ddgs.text(
                    str(query), max_results=max_results,
                    region="jp-jp")
            return _format_search_results(
                results, max_results=max_results)
        except Exception:
            if attempt >= max_attempts:
                raise
            time.sleep(retry_delay_seconds)

