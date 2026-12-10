"""AI相談の実行入口（Issue #75 第2段、Issue #420 で分割）。

関心事ごとの実体は分割先モジュールに置く。
- プロンプト組み立て: core/ai_prompt.py
- API呼び出しと応答解釈: core/ai_chat_client.py
- ツール往復の実行ループ／フェーズ制御: core/ai_consultation_runner.py
- 応答変換と画面用データ: core/ai_consultation_display.py
- 文脈の組み立て: core/ai_context.py

このモジュールは、相談レコードの読み取りから実行・確定までの
オーケストレーション（run_consultation）と永続化の確定処理を持ち、
分割先の名前を再エクスポートして従来の import 経路を保つ。
テストが差し替える境界（db／emit_event／time／execute_tool／
_post_chat／_timed_post_chat／_run_with_tools）はここに置き、
分割先へは呼び出し時点でこのモジュールの名前を渡す。回答本文・文脈・
APIキーはログに出さない。
"""
import logging
import time

from app.core.ai_chat_client import (
    _accumulate_usage,
    _connection_timeout as _connection_timeout,
    _extract_answer as _extract_answer,
    _message_of,
    _new_stats as _new_stats,
    _response_error_summary as _response_error_summary,
    _summary_attrs,
    post_chat as _post_chat_impl,
)
from app.core.ai_consultation_display import (
    STATUS_LABELS as STATUS_LABELS,
    _display_row as _display_row,
    consultation_out as consultation_out,
    load_ai_section as load_ai_section,
    load_consultation_display as load_consultation_display,
)
from app.core.ai_consultation_runner import (
    FINAL_GENERATION_TOOL_CALL_ERROR as FINAL_GENERATION_TOOL_CALL_ERROR,
    MAX_FINAL_CALCULATE_ROUNDS as MAX_FINAL_CALCULATE_ROUNDS,
    MAX_TOOL_ROUNDS as MAX_TOOL_ROUNDS,
    _emit_round,
    run_with_tools as _run_with_tools_impl,
)
from app.core.ai_prompt import (
    BASE_INSTRUCTION,
    FINAL_RETRY_INSTRUCTION as FINAL_RETRY_INSTRUCTION,
    REQUEST_BRIDGE as REQUEST_BRIDGE,
    TOOL_CARD_GUIDANCE,
    build_messages as build_messages,
)
from app.core.ai_settings import sampling_params
from app.core.ai_tools import execute_tool
from app.db import db
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

logger = logging.getLogger(__name__)


def _post_chat(connection, messages, tools=None, timeout=None):
    """API呼び出しの差し替え境界。実体は ai_chat_client.post_chat。"""
    return _post_chat_impl(
        connection, messages, tools=tools, timeout=timeout)


def _timed_post_chat(connection, messages, stats, tools=None,
                     timeout=None):
    """API呼び出しを行い (応答, 所要秒) を返し、usage を stats に足す。"""
    started = time.monotonic()
    body = _post_chat(connection, messages, tools=tools, timeout=timeout)
    elapsed = time.monotonic() - started
    _accumulate_usage(stats, body)
    return body, elapsed


def _call_chat_completions(connection, messages):
    return _extract_answer(_post_chat(connection, messages))


def _run_with_tools(connection, messages, consultation_id, started,
                    counter=None, stats=None):
    """実行ループの差し替え境界。

    実体は ai_consultation_runner.run_with_tools で、API呼び出し・
    ツール実行・イベント記録・単調時計はこのモジュールの名前
    （差し替え境界）を呼び出し時点で渡す。
    """
    return _run_with_tools_impl(
        connection, messages, consultation_id, started, counter, stats,
        timed_post_chat=_timed_post_chat, execute_tool=execute_tool,
        emit_event=emit_event, monotonic=time.monotonic)


def _finish(conn, consultation_id, status, answer, error, elapsed,
            tool_calls_count=0):
    # 回答本文・失敗理由は外部由来のため、保存前に制御文字を
    # 除去する（ツールON/OFFどちらの経路もここを通る。#415）。
    conn.execute(
        "UPDATE ai_consultations SET status=%s, answer=%s, error=%s,"
        " elapsed_seconds=%s, tool_calls_count=%s WHERE id=%s",
        (status, strip_control_chars(answer),
         strip_control_chars(error), elapsed, tool_calls_count,
         consultation_id),
    )
    conn.commit()


def _finish_failed(consultation_id, reason, elapsed, tool_calls_count=0):
    """失敗の確定を試みる。確定自体の失敗で実行を止めないが、
    確定できなかった事実は ERROR ログに残す（痕跡なく running の
    まま残ることを防ぐ）。"""
    try:
        with db() as conn:
            _finish(conn, consultation_id, "failed", None, reason, elapsed,
                    tool_calls_count)
    except Exception as e:
        try:
            emit_event(
                "ai_consultation.finish_failed", severity="ERROR",
                consultation_id=consultation_id, reason=reason,
                error=f"{e.__class__.__name__}: {e}",
            )
        except Exception:
            logger.exception(
                "AI相談の失敗確定に失敗し、ログ記録もできませんでした"
                " consultation_id=%s", consultation_id)


def _snapshot_sampling_params(conn, consultation_id, connection):
    """実際に使う生成パラメータの控えを相談レコードへ確定させる。

    送信前に書くので、接続を後から変えても書き換わらず、
    APIが失敗した相談にも残る。
    """
    params = sampling_params(connection)
    conn.execute(
        "UPDATE ai_consultations SET temperature=%s,"
        " top_p=%s, top_k=%s, repeat_penalty=%s"
        " WHERE id=%s",
        (params["temperature"], params["top_p"],
         params["top_k"], params["repeat_penalty"],
         consultation_id),
    )
    conn.commit()


def run_consultation(consultation_id):
    """相談を非同期に実行し、成功・失敗いずれかに必ず確定させる。"""
    started = time.monotonic()
    tool_calls_count = 0
    stats = _new_stats()
    try:
        with db() as conn:
            row = conn.execute(
                "SELECT * FROM ai_consultations WHERE id = %s",
                (consultation_id,),
            ).fetchone()
            if row is None:
                return
            connection = conn.execute(
                "SELECT * FROM ai_connections WHERE id = %s",
                (row["connection_id"],),
            ).fetchone()
            if connection is not None:
                _snapshot_sampling_params(conn, consultation_id, connection)
        if connection is None:
            raise RuntimeError("モデル接続が削除されています")
        messages = build_messages(
            row["skill_markdown"], row["context"], row["request"])
        tools_enabled = False
        try:
            tools_enabled = bool(connection.get("tools_enabled"))
        except Exception:
            tools_enabled = False
        if tools_enabled:
            messages[0]["content"] = BASE_INSTRUCTION + TOOL_CARD_GUIDANCE
            counter = [0]
            try:
                answer, tool_calls_count = _run_with_tools(
                    connection, messages, consultation_id, started,
                    counter, stats)
            except Exception:
                tool_calls_count = counter[0]
                raise
        else:
            body, round_elapsed = _timed_post_chat(
                connection, messages, stats)
            answer = _extract_answer(body)
            content = _message_of(body).get("content")
            _emit_round(consultation_id, 1, "structured", 0,
                        content if isinstance(content, str) else answer,
                        round_elapsed, stats, emit_event=emit_event)
        elapsed = time.monotonic() - started
        with db() as conn:
            _finish(conn, consultation_id, "succeeded", answer, None,
                    elapsed, tool_calls_count)
        emit_event(
            "ai_consultation.completed",
            consultation_id=consultation_id, code=row["code"],
            elapsed_seconds=round(elapsed, 3),
            **_summary_attrs(stats),
        )
    except Exception as e:
        elapsed = time.monotonic() - started
        # 失敗理由は保存とログ（app_logs）の両方へ行くため、
        # 生成時点で制御文字を除去する（#415）。
        reason = strip_control_chars(str(e)) or e.__class__.__name__
        _finish_failed(consultation_id, reason, elapsed, tool_calls_count)
        emit_event(
            "ai_consultation.failed", severity="ERROR",
            consultation_id=consultation_id, reason=reason,
            **_summary_attrs(stats),
        )

