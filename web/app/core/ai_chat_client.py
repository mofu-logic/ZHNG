"""OpenAI互換 API（chat/completions）への呼び出しと応答の解釈。

Issue #420 で ai_consultation から分割。HTTP 呼び出し本体
（post_chat）、応答からの回答抽出、接続タイムアウトの解決、
ラウンド統計（usage の集計）を置く。APIキーはログに出さない。
"""
import httpx

from app.core.ai_settings import DEFAULT_TIMEOUT_SECONDS, sampling_params


def _response_error_summary(response):
    try:
        body = response.json()
    except Exception:
        return ""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
        if body.get("message"):
            return str(body["message"])
    return ""


def _extract_answer(body):
    if isinstance(body, dict):
        choices = body.get("choices")
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") or {}
            if message.get("content"):
                return str(message["content"])
            if choices[0].get("text"):
                return str(choices[0]["text"])
        for key in ("answer", "content", "text"):
            if body.get(key):
                return str(body[key])
    raise RuntimeError("APIの応答から回答本文を読み取れませんでした")


def post_chat(connection, messages, tools=None, timeout=None):
    url = connection["endpoint"].rstrip("/") + "/chat/completions"
    headers = {}
    if connection["api_key"]:
        headers["Authorization"] = f"Bearer {connection['api_key']}"
    # connection は dict／DB行（dict_row）で、いずれも .get を持つ。
    if timeout is None:
        timeout = _connection_timeout(connection)
    payload = {"model": connection["model"], "messages": list(messages)}
    # 生成パラメータは設定した項目だけを送る（空欄は含めず、
    # サーバ既定のまま。0 も設定値として送る）。
    for name, value in sampling_params(connection).items():
        if value is not None:
            payload[name] = value
    if tools:
        payload["tools"] = tools
    try:
        with httpx.Client(timeout=float(timeout)) as client:
            response = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        raise RuntimeError(
            "APIへの接続がタイムアウトしました。"
            "時間をおいて新しい相談として再実行してください")
    except httpx.HTTPError as e:
        raise RuntimeError(
            f"APIに接続できませんでした: {e.__class__.__name__}: {e}")
    if response.status_code >= 400:
        summary = _response_error_summary(response)
        detail = f"HTTP {response.status_code}"
        if summary:
            detail += f": {summary}"
        raise RuntimeError(f"APIがエラーを返しました（{detail}）")
    try:
        body = response.json()
    except Exception:
        raise RuntimeError("APIの応答が不正で回答を読み取れませんでした")
    return body


def _connection_timeout(connection):
    raw_timeout = connection.get("timeout_seconds")
    return (
        float(raw_timeout) if raw_timeout is not None
        else float(DEFAULT_TIMEOUT_SECONDS))


def _new_stats():
    return {"rounds": 0, "input_tokens": 0, "output_tokens": 0,
            "has_usage": False}


def _accumulate_usage(stats, body):
    if stats is None or not isinstance(body, dict):
        return
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return
    if "prompt_tokens" not in usage and "completion_tokens" not in usage:
        return
    stats["has_usage"] = True
    for source_key, stats_key in (
            ("prompt_tokens", "input_tokens"),
            ("completion_tokens", "output_tokens")):
        try:
            stats[stats_key] += int(usage.get(source_key) or 0)
        except (TypeError, ValueError):
            pass


def _summary_attrs(stats):
    attrs = {"rounds": stats["rounds"] if stats else 0}
    if stats and stats.get("has_usage"):
        attrs["input_tokens"] = stats["input_tokens"]
        attrs["output_tokens"] = stats["output_tokens"]
    return attrs


def _message_of(body):
    if isinstance(body, dict):
        choices = body.get("choices")
        if isinstance(choices, list) and choices:
            return choices[0].get("message") or {}
    return {}
