"""OpenAI互換 API（chat/completions）への呼び出しと応答の解釈。

Issue #420 で ai_consultation から分割。HTTP 呼び出し本体
（post_chat）、応答からの回答抽出、接続タイムアウトの解決、
ラウンド統計（usage の集計）を置く。APIキーはログに出さない。

生成はストリーミング（SSE）で受け取り、従来の非ストリーミング
応答と同じ形に組み立てて返す（Issue #470）。取消を検知したら
接続を閉じて即座に解放する。stream を無視して JSON をそのまま
返す接続先は、従来形式の応答として受け取る。
"""
import json
import logging
import queue
import threading
import time

import httpx

from app.core.ai_settings import DEFAULT_TIMEOUT_SECONDS, sampling_params
# 一時デバッグ（Issue #472）。外し方は ai_trace_debug 参照。
from app.core.ai_trace_debug import open_trace

logger = logging.getLogger(__name__)

# 取消と制限時間の確認間隔（秒）。チャンクが来ない間もこの間隔で
# 検知する。取消判定は DB 参照のため、チャンクごとには行わない。
_CANCEL_POLL_SECONDS = 0.25

_TIMEOUT_MESSAGE = (
    "APIへの接続がタイムアウトしました。"
    "時間をおいて新しい相談として再実行してください")
_INVALID_MESSAGE = "APIの応答が不正で回答を読み取れませんでした"


class ConsultationCancelled(Exception):
    """利用者が相談を取り消したため、実行を止めることを表す内部例外。

    取消の確定（status=cancelled）は停止操作の時点で済んでおり、
    実行側は生成中（接続を閉じる）・フェーズ・ラウンドの境目で
    これを検知して止まり、結果を捨てる（Issue #466、#470）。
    """


def _error_summary_from_body(body):
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
        if body.get("message"):
            return str(body["message"])
    return ""


def _response_error_summary(response):
    try:
        body = response.json()
    except Exception:
        return ""
    return _error_summary_from_body(body)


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


def _new_stream_state():
    return {"role": None, "content": [], "reasoning_content": [],
            "tool_calls": [], "finish_reason": None, "usage": None}


def _apply_tool_call_delta(state, call):
    if not isinstance(call, dict):
        return
    index = call.get("index")
    if not isinstance(index, int):
        index = len(state["tool_calls"])
    while len(state["tool_calls"]) <= index:
        state["tool_calls"].append({
            "id": None, "type": "function",
            "function": {"name": "", "arguments": ""}})
    slot = state["tool_calls"][index]
    slot["id"] = call.get("id") or slot["id"]
    slot["type"] = call.get("type") or slot["type"]
    func = call.get("function") or {}
    if isinstance(func, dict):
        for key in ("name", "arguments"):
            fragment = func.get(key)
            if isinstance(fragment, str):
                slot["function"][key] += fragment


def _apply_stream_chunk(state, chunk, trace):
    if not isinstance(chunk, dict):
        raise RuntimeError(_INVALID_MESSAGE)
    if chunk.get("error") is not None:
        summary = _error_summary_from_body(chunk) or "詳細不明"
        raise RuntimeError(f"APIがエラーを返しました（{summary}）")
    usage = chunk.get("usage")
    if isinstance(usage, dict):
        state["usage"] = usage
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return
    choice = choices[0]
    if not isinstance(choice, dict):
        return
    if choice.get("finish_reason"):
        state["finish_reason"] = choice["finish_reason"]
    delta = choice.get("delta") or {}
    if not isinstance(delta, dict):
        return
    if delta.get("role"):
        state["role"] = delta["role"]
    # 思考→本文の順に処理し、トレースにも届いた順で残す
    # （一時デバッグ、Issue #472）。
    for key in ("reasoning_content", "content"):
        fragment = delta.get(key)
        if isinstance(fragment, str):
            state[key].append(fragment)
            trace.write_fragment(key, fragment)
    for call in delta.get("tool_calls") or []:
        _apply_tool_call_delta(state, call)


def _apply_stream_line(state, line, trace):
    text = line.strip() if isinstance(line, str) else ""
    if not text or text.startswith(":") or not text.startswith("data:"):
        return
    data = text[len("data:"):].strip()
    if data == "[DONE]":
        return
    try:
        chunk = json.loads(data)
    except Exception:
        raise RuntimeError(_INVALID_MESSAGE)
    _apply_stream_chunk(state, chunk, trace)


def _stream_body(state):
    """組み立てたストリームを従来の応答形式にする。"""
    message = {
        "role": state["role"] or "assistant",
        "content": "".join(state["content"]) if state["content"] else None,
    }
    if state["reasoning_content"]:
        message["reasoning_content"] = "".join(state["reasoning_content"])
    if state["tool_calls"]:
        message["tool_calls"] = state["tool_calls"]
    body = {"choices": [{"index": 0, "message": message,
                          "finish_reason": state["finish_reason"]}]}
    if state["usage"] is not None:
        body["usage"] = state["usage"]
    return body


def _read_stream(holder, url, payload, headers, timeout, events):
    """読み取りスレッド本体。行・一括応答・例外を events へ渡す。

    取消・制限時間の判断は呼び出し側（メインスレッド）が行い、
    接続を閉じるのも呼び出し側。ここは受け取ったものをそのまま
    渡すだけにする。
    """
    try:
        with httpx.Client(timeout=float(timeout)) as client:
            holder["client"] = client
            with client.stream(
                    "POST", url, json=payload, headers=headers) as response:
                holder["response"] = response
                if response.status_code >= 400:
                    response.read()
                    summary = _response_error_summary(response)
                    detail = f"HTTP {response.status_code}"
                    if summary:
                        detail += f": {summary}"
                    raise RuntimeError(
                        f"APIがエラーを返しました（{detail}）")
                content_type = (
                    response.headers.get("content-type") or "")
                if "application/json" in content_type:
                    # stream に対応せず JSON を返す接続先は、
                    # 従来形式の応答として受け取る（Issue #470）。
                    response.read()
                    try:
                        body = response.json()
                    except Exception:
                        raise RuntimeError(_INVALID_MESSAGE)
                    events.put(("body", body))
                    return
                for line in response.iter_lines():
                    events.put(("line", line))
        events.put(("done", None))
    except BaseException as e:
        events.put(("error", e))


def _close_stream(holder):
    """接続を閉じる。失敗しても取消・失敗の確定は止めない。"""
    for key in ("response", "client"):
        target = holder.get(key)
        if target is None:
            continue
        try:
            target.close()
        except Exception:
            logger.warning(
                "AI生成の接続を閉じられませんでした", exc_info=True)


def _map_stream_error(error):
    if isinstance(error, httpx.TimeoutException):
        return RuntimeError(_TIMEOUT_MESSAGE)
    if isinstance(error, httpx.HTTPError):
        return RuntimeError(
            f"APIに接続できませんでした: "
            f"{error.__class__.__name__}: {error}")
    return error


def post_chat(connection, messages, tools=None, timeout=None,
              is_cancelled=None, trace_label=None, extra_params=None):
    """生成をストリーミングで受け取り、従来形式の応答 dict を返す。

    取消（is_cancelled が真）を検知したら接続を閉じて
    ConsultationCancelled を送出する。チャンクが来ない間も
    検知できるよう、読み取りは別スレッドで行い、ここでは
    間隔を置いて確認しながら組み立てる。timeout は従来どおり
    生成全体の制限時間として効かせる。trace_label が与えられた
    ときは、生成の断片をファイルへ逐次追記する（一時デバッグ、
    Issue #472。外し方は ai_trace_debug 参照）。
    """
    url = connection["endpoint"].rstrip("/") + "/chat/completions"
    headers = {}
    if connection["api_key"]:
        headers["Authorization"] = f"Bearer {connection['api_key']}"
    # connection は dict／DB行（dict_row）で、いずれも .get を持つ。
    if timeout is None:
        timeout = _connection_timeout(connection)
    if is_cancelled is not None and is_cancelled():
        raise ConsultationCancelled("相談が取り消されました")
    if float(timeout) <= 0:
        raise RuntimeError(_TIMEOUT_MESSAGE)
    payload = {"model": connection["model"], "messages": list(messages),
               "stream": True,
               # トークン使用量の記録を従来どおり維持するため、
               # 最終チャンクに usage を含めるよう求める。
               "stream_options": {"include_usage": True}}
    # 生成パラメータは設定した項目だけを送る（空欄は含めず、
    # サーバ既定のまま。0 も設定値として送る）。
    for name, value in sampling_params(connection).items():
        if value is not None:
            payload[name] = value
    # 呼び出し側が固定する生成パラメータ（IR発表取得の
    # reasoning_effort 等、Issue #359）。接続設定より後に重ねる。
    for name, value in (extra_params or {}).items():
        if value is not None:
            payload[name] = value
    if tools:
        payload["tools"] = tools
    # 一時デバッグ（Issue #472）: 開始時点でファイルを作り、
    # 断片を逐次追記する。書けなくても生成は止めない。
    trace = open_trace(trace_label)
    events = queue.Queue()
    holder = {}
    reader = threading.Thread(
        target=_read_stream,
        args=(holder, url, payload, headers, timeout, events),
        daemon=True, name="ai-chat-stream")
    reader.start()
    state = _new_stream_state()
    deadline = time.monotonic() + float(timeout)
    last_cancel_check = time.monotonic()
    try:
        while True:
            try:
                kind, value = events.get(timeout=_CANCEL_POLL_SECONDS)
            except queue.Empty:
                kind, value = None, None
            now = time.monotonic()
            if now >= deadline:
                raise RuntimeError(_TIMEOUT_MESSAGE)
            if (is_cancelled is not None
                    and now - last_cancel_check >= _CANCEL_POLL_SECONDS):
                last_cancel_check = now
                if is_cancelled():
                    raise ConsultationCancelled("相談が取り消されました")
            if kind is None:
                continue
            if kind == "line":
                _apply_stream_line(state, value, trace)
            elif kind == "body":
                trace.write_body(value)
                return value
            elif kind == "done":
                return _stream_body(state)
            else:
                raise _map_stream_error(value)
    except BaseException:
        _close_stream(holder)
        raise
    finally:
        trace.close()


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
