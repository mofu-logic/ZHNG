"""AI相談の実行入口（Issue #75 第2段、Issue #420 で分割）。

関心事ごとの実体は分割先モジュールに置く。
- プロンプト組み立て: core/ai_prompt.py
- API呼び出しと応答解釈: core/ai_chat_client.py
- ツール往復の実行ループ／フェーズ制御: core/ai_consultation_runner.py
- フェーズ分離（計画→収集→計算→執筆）の制御: core/ai_consultation_phased.py
- 応答変換と画面用データ: core/ai_consultation_display.py
- 文脈の組み立て: core/ai_context.py

このモジュールは、相談レコードの読み取りから実行・確定までの
オーケストレーション（run_consultation）と永続化の確定処理を持ち、
分割先の名前を再エクスポートして従来の import 経路を保つ。
テストが差し替える境界（db／emit_event／time／execute_tool／
_post_chat／_timed_post_chat／_run_with_tools と、往復上限・
ツール定義の定数）はここに置き、分割先へは呼び出し時点で
このモジュールの名前を渡す。注入が必要な分割先の関数は、
分割前の署名のラッパーをここに置いて旧来の呼び方を保つ。
他モジュールが正の import 名（httpx／json／parse_text_tool_calls／
DEFAULT_TIMEOUT_SECONDS 等）は名前の再エクスポートのみで、
このモジュール経由の差し替えは分割先の内部には効かない。
回答本文・文脈・APIキーはログに出さない。
"""
import json as json
import logging
import time

import httpx as httpx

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
    ConsultationCancelled as ConsultationCancelled,
    FINAL_GENERATION_TOOL_CALL_ERROR as FINAL_GENERATION_TOOL_CALL_ERROR,
    MAX_FINAL_CALCULATE_ROUNDS as MAX_FINAL_CALCULATE_ROUNDS,
    MAX_TOOL_ROUNDS as MAX_TOOL_ROUNDS,
    _FinalRetryNeeded as _FinalRetryNeeded,
    _emit_final_retry as _emit_final_retry_impl,
    _emit_round as _emit_round_impl,
    _emit_unparseable_round as _emit_unparseable_round_impl,
    _execute_tool_calls as _execute_tool_calls_impl,
    _format_kind as _format_kind,
    _healed_assistant_message as _healed_assistant_message,
    _parse_text_tool_calls_or_raise as _parse_text_tool_calls_or_raise_impl,
    _raise_if_cancelled,
    _raise_if_disallowed_tool_calls as _raise_if_disallowed_tool_calls,
    _remaining_or_raise as _remaining_or_raise_impl,
    _retry_final_generation as _retry_final_generation_impl,
    _run_generation_phase as _run_generation_phase_impl,
    run_with_tools as _run_with_tools_impl,
)
from app.core.ai_consultation_phased import (
    run_phased as _run_phased_impl,
)
from app.core.ai_prompt import (
    BASE_INSTRUCTION as BASE_INSTRUCTION,
    CALCULATE_GUIDANCE,
    FINAL_RETRY_INSTRUCTION as FINAL_RETRY_INSTRUCTION,
    REQUEST_BRIDGE as REQUEST_BRIDGE,
    TOOL_CARD_GUIDANCE,
    build_messages as build_messages,
)
from app.core.ai_settings import (
    DEFAULT_TIMEOUT_SECONDS as DEFAULT_TIMEOUT_SECONDS,
    effective_max_tool_rounds,
    parse_skill_frontmatter as parse_skill_frontmatter,
    request_template_out as request_template_out,
    sampling_params,
)
from app.core.ai_tool_call_text import (
    parse_text_tool_calls as parse_text_tool_calls,
)
from app.core.ai_tool_definitions import (
    CALCULATE_TOOL_DEFINITIONS as CALCULATE_TOOL_DEFINITIONS,
    TOOL_DEFINITIONS as TOOL_DEFINITIONS,
)
from app.core.ai_tools import execute_tool
# 一時デバッグ（Issue #472）。外し方は ai_trace_debug 参照。
from app.core.ai_trace_debug import call_with_trace_label
from app.db import db
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

logger = logging.getLogger(__name__)


def _post_chat(connection, messages, tools=None, timeout=None,
               is_cancelled=None, trace_label=None):
    """API呼び出しの差し替え境界。実体は ai_chat_client.post_chat。

    trace_label は生成トレース（一時デバッグ、Issue #472）用。
    """
    return _post_chat_impl(
        connection, messages, tools=tools, timeout=timeout,
        is_cancelled=is_cancelled, trace_label=trace_label)


def _timed_post_chat(connection, messages, stats, tools=None,
                     timeout=None, is_cancelled=None, trace_label=None):
    """API呼び出しを行い (応答, 所要秒) を返し、usage を stats に足す。

    trace_label は生成トレース（一時デバッグ、Issue #472）用で、
    受け付けない差し替え先（既存テストのフェイク）には渡さない。
    """
    started = time.monotonic()
    body = call_with_trace_label(
        _post_chat, connection, messages, tools=tools, timeout=timeout,
        is_cancelled=is_cancelled, trace_label=trace_label)
    elapsed = time.monotonic() - started
    _accumulate_usage(stats, body)
    return body, elapsed


def _call_chat_completions(connection, messages):
    return _extract_answer(_post_chat(connection, messages))


# 以下は分割前の署名を保つラッパー。実体は
# ai_consultation_runner にあり、差し替え境界（emit_event／
# execute_tool／_timed_post_chat／time）は呼び出し時点で
# このモジュールの名前を渡す。


def _emit_round(consultation_id, round_no, source, tool_calls_count,
                content, elapsed, stats=None):
    return _emit_round_impl(
        consultation_id, round_no, source, tool_calls_count, content,
        elapsed, stats, emit_event=emit_event)


def _remaining_or_raise(deadline):
    return _remaining_or_raise_impl(deadline, time.monotonic)


def _parse_text_tool_calls_or_raise(content, consultation_id=None,
                                    round_no=None):
    return _parse_text_tool_calls_or_raise_impl(
        content, consultation_id, round_no, emit_event=emit_event)


def _emit_unparseable_round(consultation_id, round_no, content, elapsed,
                            stats):
    return _emit_unparseable_round_impl(
        consultation_id, round_no, content, elapsed, stats,
        emit_event=emit_event)


def _execute_tool_calls(current, tool_calls, consultation_id, count,
                        counter=None, phase=None):
    return _execute_tool_calls_impl(
        current, tool_calls, consultation_id, count, counter,
        phase=phase, execute_tool=execute_tool)


def _emit_final_retry(consultation_id, succeeded):
    return _emit_final_retry_impl(
        consultation_id, succeeded, emit_event=emit_event)


def _retry_final_generation(connection, current, consultation_id,
                            deadline, stats, count, original_error,
                            is_cancelled=None):
    return _retry_final_generation_impl(
        connection, current, consultation_id, deadline, stats, count,
        original_error, timed_post_chat=_timed_post_chat,
        emit_event=emit_event, monotonic=time.monotonic,
        is_cancelled=is_cancelled)


def _run_generation_phase(connection, current, consultation_id, deadline,
                          stats, count, counter, *, tools, allowed_names,
                          max_rounds, first_round_no, phase,
                          is_cancelled=None):
    return _run_generation_phase_impl(
        connection, current, consultation_id, deadline, stats, count,
        counter, tools=tools, allowed_names=allowed_names,
        max_rounds=max_rounds, first_round_no=first_round_no,
        phase=phase, timed_post_chat=_timed_post_chat,
        execute_tool=execute_tool, emit_event=emit_event,
        monotonic=time.monotonic, is_cancelled=is_cancelled)


def _run_with_tools(connection, messages, consultation_id, started,
                    counter=None, stats=None, max_tool_rounds=None,
                    phased=False, tools_enabled=True, on_phase=None,
                    on_plan=None, on_collected=None,
                    on_calculations=None, is_cancelled=None,
                    inputs=None):
    """実行ループの差し替え境界。

    実体は ai_consultation_runner.run_with_tools で、API呼び出し・
    ツール実行・イベント記録・単調時計はこのモジュールの名前
    （差し替え境界）を呼び出し時点で渡す。通常フェーズの往復上限は
    接続ごとの設定（Issue #424）を使い、未設定の接続ではこの
    モジュールの MAX_TOOL_ROUNDS（既定値の差し替え境界）に倒す。
    最終フェーズの上限は接続設定の影響を受けない。
    """
    if max_tool_rounds is None:
        max_tool_rounds = effective_max_tool_rounds(
            connection.get("max_tool_rounds"), default=MAX_TOOL_ROUNDS)
    if phased:
        return _run_phased_impl(
            connection, inputs or {}, consultation_id, started, counter,
            stats, timed_post_chat=_timed_post_chat,
            execute_tool=execute_tool, emit_event=emit_event,
            monotonic=time.monotonic,
            max_tool_rounds=max_tool_rounds,
            max_final_calculate_rounds=MAX_FINAL_CALCULATE_ROUNDS,
            tool_definitions=TOOL_DEFINITIONS,
            calculate_tool_definitions=CALCULATE_TOOL_DEFINITIONS,
            tools_enabled=tools_enabled, on_phase=on_phase,
            on_plan=on_plan, on_collected=on_collected,
            on_calculations=on_calculations,
            is_cancelled=is_cancelled)
    return _run_with_tools_impl(
        connection, messages, consultation_id, started, counter, stats,
        timed_post_chat=_timed_post_chat, execute_tool=execute_tool,
        emit_event=emit_event, monotonic=time.monotonic,
        max_tool_rounds=max_tool_rounds,
        max_final_calculate_rounds=MAX_FINAL_CALCULATE_ROUNDS,
        tool_definitions=TOOL_DEFINITIONS,
        calculate_tool_definitions=CALCULATE_TOOL_DEFINITIONS,
        is_cancelled=is_cancelled)


def _finish(conn, consultation_id, status, answer, error, elapsed,
            tool_calls_count=0):
    """完了・失敗を確定する。実行中の行だけを更新し、件数を返す。

    取消済みの行は上書きしない（Issue #466）。0件なら、実行中に
    取り消されていたことを表す。
    """
    # 回答本文・失敗理由は外部由来のため、保存前に制御文字を
    # 除去する（ツールON/OFFどちらの経路もここを通る。#415）。
    cur = conn.execute(
        "UPDATE ai_consultations SET status=%s, answer=%s, error=%s,"
        " elapsed_seconds=%s, tool_calls_count=%s"
        " WHERE id=%s AND status='running'",
        (status, strip_control_chars(answer),
         strip_control_chars(error), elapsed, tool_calls_count,
         consultation_id),
    )
    conn.commit()
    return cur.rowcount


def _finish_failed(consultation_id, reason, elapsed, tool_calls_count=0):
    """失敗の確定を試みる。確定自体の失敗で実行を止めないが、
    確定できなかった事実は ERROR ログに残す（痕跡なく running の
    まま残ることを防ぐ）。"""
    try:
        with db() as conn:
            return _finish(
                conn, consultation_id, "failed", None, reason, elapsed,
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
    return 0


def _snapshot_used_settings(conn, consultation_id, connection,
                            instruction, max_tool_rounds,
                            phase_separation_enabled=False):
    """実際に使う設定の控えを相談レコードへ確定させる。

    生成パラメータに加え、使ったベース指示と往復上限（空欄接続
    では既定文・既定上限）を残す（Issue #424）。フェーズ分離の
    有効／無効も同じく残す（Issue #407）。送信前に書くので、
    接続を後から変えても書き換わらず、APIが失敗した相談にも残る。
    ベース指示と往復上限の控えはユーザー表示しない。
    """
    params = sampling_params(connection)
    conn.execute(
        "UPDATE ai_consultations SET temperature=%s,"
        " top_p=%s, top_k=%s, repeat_penalty=%s,"
        " base_instruction=%s, max_tool_rounds=%s,"
        " phase_separation_enabled=%s"
        " WHERE id=%s AND status='running'",
        (params["temperature"], params["top_p"],
         params["top_k"], params["repeat_penalty"],
         instruction, max_tool_rounds, phase_separation_enabled,
         consultation_id),
    )
    conn.commit()


def _progress_writer(consultation_id, column):
    """実行中の段階・計画・計算一覧を相談レコードへ保存する関数。

    計画と計算一覧はモデル由来のため、保存前に制御文字を除去
    する（#415）。保存の失敗で相談自体を止めないが、痕跡なく
    消えないよう ERROR ログに残す（本文は含めない）。
    """
    sql = {
        "current_phase":
            "UPDATE ai_consultations SET current_phase=%s"
            " WHERE id=%s AND status='running'",
        "plan_text":
            "UPDATE ai_consultations SET plan_text=%s"
            " WHERE id=%s AND status='running'",
        "calculation_text":
            "UPDATE ai_consultations SET calculation_text=%s"
            " WHERE id=%s AND status='running'",
        "collection_text":
            "UPDATE ai_consultations SET collection_text=%s"
            " WHERE id=%s AND status='running'",
    }[column]

    def write(value):
        try:
            with db() as conn:
                conn.execute(
                    sql,
                    (strip_control_chars(value), consultation_id),
                )
                conn.commit()
        except Exception as e:
            emit_event(
                "ai_consultation.progress_failed", severity="ERROR",
                consultation_id=consultation_id, column=column,
                error=f"{e.__class__.__name__}: {e}",
            )
    return write


def _is_cancelled(consultation_id):
    """相談が実行中でなくなっていたら真（取消・削除の検知）。"""
    with db() as conn:
        row = conn.execute(
            "SELECT status FROM ai_consultations WHERE id = %s",
            (consultation_id,),
        ).fetchone()
    return row is None or row["status"] != "running"


def _emit_stop_detected(consultation_id, elapsed):
    """実行側が取消を検知して止まったことを記録する。

    取消の確定自体は停止操作の時点で ai_consultation.cancelled
    として記録済みで、ここでは実際に止まった時点だけを残す
    （境目までの遅れを測れるようにするため。回答本文は含めない）。
    """
    emit_event(
        "ai_consultation.stop_detected",
        consultation_id=consultation_id,
        elapsed_seconds=round(elapsed, 3),
    )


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
            if row["status"] != "running":
                # 開始前に取り消されていたら実行しない
                _emit_stop_detected(
                    consultation_id, time.monotonic() - started)
                return
            connection = conn.execute(
                "SELECT * FROM ai_connections WHERE id = %s",
                (row["connection_id"],),
            ).fetchone()
            instruction = None
            max_tool_rounds = None
            phased = False
            if connection is not None:
                instruction = BASE_INSTRUCTION
                max_tool_rounds = effective_max_tool_rounds(
                    connection.get("max_tool_rounds"),
                    default=MAX_TOOL_ROUNDS)
                phased = bool(
                    connection.get("phase_separation_enabled"))
                _snapshot_used_settings(
                    conn, consultation_id, connection,
                    instruction, max_tool_rounds,
                    phase_separation_enabled=phased)
        if connection is None:
            raise RuntimeError("モデル接続が削除されています")
        messages = build_messages(
            row["skill_markdown"], row["context"], row["request"])
        tools_enabled = False
        try:
            tools_enabled = bool(connection.get("tools_enabled"))
        except Exception:
            tools_enabled = False
        if tools_enabled or phased:
            # ツール案内は固定で、編集対象のベース指示の後ろに付く。
            # フェーズ分離で Web 参照が無効な場合は、計算の案内
            # だけを付ける（Issue #407）。
            guidance = (
                TOOL_CARD_GUIDANCE if tools_enabled
                else CALCULATE_GUIDANCE)
            messages[0]["content"] = instruction + guidance
            counter = [0]
            try:
                answer, tool_calls_count = _run_with_tools(
                    connection, messages, consultation_id, started,
                    counter, stats, max_tool_rounds=max_tool_rounds,
                    phased=phased, tools_enabled=tools_enabled,
                    on_phase=_progress_writer(
                        consultation_id, "current_phase"),
                    on_plan=_progress_writer(
                        consultation_id, "plan_text"),
                    on_collected=_progress_writer(
                        consultation_id, "collection_text"),
                    on_calculations=_progress_writer(
                        consultation_id, "calculation_text"),
                    is_cancelled=lambda: _is_cancelled(consultation_id),
                    inputs={
                        "skill_markdown": row["skill_markdown"],
                        "context": row["context"],
                        "request": row["request"],
                    })
            except Exception:
                tool_calls_count = counter[0]
                raise
        else:
            _raise_if_cancelled(lambda: _is_cancelled(consultation_id))
            # 一時デバッグ（Issue #472）: ツールなし・非フェーズの
            # 生成もトレース対象にする。
            body, round_elapsed = call_with_trace_label(
                _timed_post_chat, connection, messages, stats,
                is_cancelled=lambda: _is_cancelled(consultation_id),
                trace_label=(
                    f"consultation-{consultation_id}-normal-round-1"))
            _raise_if_cancelled(lambda: _is_cancelled(consultation_id))
            answer = _extract_answer(body)
            content = _message_of(body).get("content")
            _emit_round(consultation_id, 1, "structured", 0,
                        content if isinstance(content, str) else answer,
                        round_elapsed, stats)
        elapsed = time.monotonic() - started
        with db() as conn:
            finished = _finish(
                conn, consultation_id, "succeeded", answer, None,
                elapsed, tool_calls_count)
        if not finished:
            _emit_stop_detected(consultation_id, elapsed)
            return
        emit_event(
            "ai_consultation.completed",
            consultation_id=consultation_id, code=row["code"],
            elapsed_seconds=round(elapsed, 3),
            **_summary_attrs(stats),
        )
    except ConsultationCancelled:
        _emit_stop_detected(
            consultation_id, time.monotonic() - started)
    except Exception as e:
        elapsed = time.monotonic() - started
        # 失敗理由は保存とログ（app_logs）の両方へ行くため、
        # 生成時点で制御文字を除去する（#415）。
        reason = strip_control_chars(str(e)) or e.__class__.__name__
        finished = _finish_failed(
            consultation_id, reason, elapsed, tool_calls_count)
        if not finished:
            try:
                cancelled = _is_cancelled(consultation_id)
            except Exception:
                cancelled = False
            if cancelled:
                _emit_stop_detected(consultation_id, elapsed)
                return
        emit_event(
            "ai_consultation.failed", severity="ERROR",
            consultation_id=consultation_id, reason=reason,
            **_summary_attrs(stats),
        )

