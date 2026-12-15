"""AI相談のツール往復の実行ループとフェーズ制御。

Issue #420 で ai_consultation から分割。通常／最終／確定フェーズの
切り替え、テキスト形式ツールコールのヒーリング、最終生成の再送救済、
ラウンド記録を置く。API呼び出し・ツール実行・イベント記録・単調時計と、往復上限・
ツール定義は呼び出し側から受け取る（差し替え境界は ai_consultation
側に残し、ファサード経由の定数差し替えを静かに無効にしないため）。
回答本文はログに出さない。
"""
import json

from app.core.ai_chat_client import (
    ConsultationCancelled as ConsultationCancelled,
    _connection_timeout,
    _extract_answer,
    _message_of,
)
from app.core.ai_prompt import FINAL_RETRY_INSTRUCTION
from app.core.ai_settings import DEFAULT_MAX_TOOL_ROUNDS
from app.core.ai_tool_call_text import parse_text_tool_calls
# 一時デバッグ（Issue #472）。外し方は ai_trace_debug 参照。
from app.core.ai_trace_debug import call_with_trace_label


FINAL_GENERATION_TOOL_CALL_ERROR = (
    "モデルが解釈できない形式でツール呼び出しを返しました"
    "（ツール往復の上限到達後の最終生成）"
)

# 通常フェーズのツール往復上限（全ツールが使える）の既定値。
# 接続ごとに設定でき（Issue #424）、未設定の接続ではこの値を使う。
# 既定値の正は ai_settings.DEFAULT_MAX_TOOL_ROUNDS。
MAX_TOOL_ROUNDS = DEFAULT_MAX_TOOL_ROUNDS
# 最終フェーズ（calculate のみ）の往復上限。calculate 自体は
# ローカルで速いが、往復ごとにモデル生成の時間とコストがかかる
# ため、通常フェーズと同じ上限で無限往復を止める。依存関係の
# ある計算を順に行う用途にはこの回数で足りる想定で、上限に
# 達したらツールなしの確定生成へ移る。
MAX_FINAL_CALCULATE_ROUNDS = 10


def _raise_if_cancelled(is_cancelled):
    """取消されていれば ConsultationCancelled を送出する。"""
    if is_cancelled is not None and is_cancelled():
        raise ConsultationCancelled("相談が取り消されました")


def _emit_round(consultation_id, round_no, source, tool_calls_count,
                content, elapsed, stats=None, *, emit_event):
    if stats is not None:
        stats["rounds"] = round_no
    emit_event(
        "ai_consultation.round",
        consultation_id=consultation_id, round=round_no, source=source,
        tool_calls_count=tool_calls_count,
        response_chars=len(content) if isinstance(content, str) else 0,
        elapsed_seconds=round(elapsed, 3),
    )


def _format_kind(content):
    if not isinstance(content, str):
        return "other"
    text = content.strip()
    if text.startswith("<"):
        return "xml"
    if text.startswith("{") or text.startswith("["):
        return "json"
    return "other"


def _remaining_or_raise(deadline, monotonic):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise RuntimeError(
            "APIへの接続がタイムアウトしました。"
            "時間をおいて新しい相談として再実行してください")
    return remaining


def _parse_text_tool_calls_or_raise(content, consultation_id=None,
                                    round_no=None, *, emit_event):
    """テキスト形式を解釈し、解釈不能なら失敗用の RuntimeError にする。"""
    try:
        return parse_text_tool_calls(content)
    except ValueError as e:
        if consultation_id is not None:
            emit_event(
                "ai_consultation.unparseable", severity="WARNING",
                consultation_id=consultation_id, round=round_no,
                response_chars=(
                    len(content) if isinstance(content, str) else 0),
                format_kind=_format_kind(content),
            )
        raise RuntimeError(
            "モデルが解釈できない形式でツール呼び出しを返しました"
            f": {e}") from e


def _emit_unparseable_round(consultation_id, round_no, content, elapsed,
                            stats, *, emit_event):
    """解釈不能で失敗したラウンドの記録を出す。

    API応答は得られているため「完了したラウンド」として数える。
    呼び出し元はテキスト形式の解釈経由（text_healing）までは判明して
    いるが、ツール件数は解釈できないため不明を表す -1 とする。
    """
    _emit_round(consultation_id, round_no, "text_healing", -1, content,
                elapsed, stats, emit_event=emit_event)


def _healed_assistant_message(content, parsed, base):
    """解釈した呼び出しを構造化 tool_calls を含む assistant 応答にする。"""
    calls = []
    for i, item in enumerate(parsed):
        calls.append({
            "id": f"call_text_{base + i + 1}",
            "type": "function",
            "function": {
                "name": item["name"],
                "arguments": json.dumps(
                    item["arguments"], ensure_ascii=False),
            },
        })
    return {"role": "assistant", "content": content,
            "tool_calls": calls}


def _execute_tool_calls(current, tool_calls, consultation_id, count,
                        counter=None, phase=None, *, execute_tool,
                        is_cancelled=None):
    """tool_calls を実行して結果を会話へ追加し、実行数を返す。"""
    for call in tool_calls:
        _raise_if_cancelled(is_cancelled)
        func = (call or {}).get("function") or {}
        try:
            arguments = json.loads(func.get("arguments") or "{}")
        except Exception:
            arguments = {}
        content = execute_tool(
            func.get("name"), arguments,
            consultation_id=consultation_id, phase=phase)
        count += 1
        if counter is not None:
            counter[0] = count
        current.append({
            "role": "tool",
            "tool_call_id": (call or {}).get("id"),
            "content": content,
        })
    return count


def _emit_final_retry(consultation_id, succeeded, *, emit_event):
    """再送の実施と結果を記録する（回答本文は含めない）。"""
    emit_event(
        "ai_consultation.final_retry",
        severity="INFO" if succeeded else "WARNING",
        consultation_id=consultation_id, succeeded=succeeded,
    )


def _retry_final_generation(connection, current, consultation_id,
                            deadline, stats, count, original_error, *,
                            timed_post_chat, emit_event, monotonic,
                            is_cancelled=None):
    """最終生成の失敗を、明示指示を末尾に足した再送1回で救済する。

    再送も全体の deadline の対象とし、残り時間がなければ再送せず
    元の失敗で確定させる。再送の応答が文章であれば回答として返し、
    ツール呼び出し等が返れば失敗で確定させる。再送はラウンドとして
    数えず、結果は ai_consultation.final_retry にのみ記録する。
    """
    _raise_if_cancelled(is_cancelled)
    try:
        remaining = _remaining_or_raise(deadline, monotonic)
    except RuntimeError:
        raise original_error
    retry_messages = list(current) + [
        {"role": "user", "content": FINAL_RETRY_INSTRUCTION}]
    try:
        # 一時デバッグ（Issue #472）: 再送の生成もトレースする。
        body, _elapsed = call_with_trace_label(
            timed_post_chat, connection, retry_messages, stats,
            timeout=remaining, is_cancelled=is_cancelled,
            trace_label=f"consultation-{consultation_id}-retry")
        message = _message_of(body)
        if message.get("tool_calls") or _parse_text_tool_calls_or_raise(
                message.get("content"), emit_event=emit_event) is not None:
            raise RuntimeError(FINAL_GENERATION_TOOL_CALL_ERROR)
        answer = _extract_answer(body)
    except RuntimeError:
        _emit_final_retry(consultation_id, False, emit_event=emit_event)
        raise
    _emit_final_retry(consultation_id, True, emit_event=emit_event)
    return answer, count


class _FinalRetryNeeded(Exception):
    """最終フェーズの応答を再送で救済すべきことを表す内部例外。

    許可されていないツール呼び出し（calculate との同時返却を
    含む）や解釈不能な応答では、どれも実行せずに再送へ進む。
    その時点までのツール実行回数を保持し、再送成功時の
    tool_calls_count に最終フェーズの実行分も数えられるように
    する。
    """

    def __init__(self, original_error, count):
        super().__init__(str(original_error))
        self.original_error = original_error
        self.count = count


def _raise_if_disallowed_tool_calls(tool_calls, allowed_names, count):
    """制限のあるフェーズで許可外のツール呼び出しがあれば再送へ進む。

    許可されたものとの同時返却でも、どれも実行せずに
    _FinalRetryNeeded を送出する。allowed_names が None の
    通常フェーズは制限なしで何もしない。
    """
    if allowed_names is None:
        return
    names = [((call or {}).get("function") or {}).get("name")
             for call in tool_calls]
    if any(name not in allowed_names for name in names):
        raise _FinalRetryNeeded(
            RuntimeError(FINAL_GENERATION_TOOL_CALL_ERROR), count)


def _run_generation_phase(connection, current, consultation_id, deadline,
                          stats, count, counter, *, tools, allowed_names,
                          max_rounds, first_round_no, phase,
                          timed_post_chat, execute_tool, emit_event,
                          monotonic, is_cancelled=None):
    """許可ツール集合と往復上限で定義される1フェーズを実行する。

    文章回答が返れば (回答, 実行回数, 次のラウンド番号) を返し、
    上限までツール往復が続けば回答を None として返す。
    allowed_names が None の通常フェーズは制限なしで、不明な
    ツールも従来どおりエラー文字列としてモデルへ返す。制限の
    ある最終・確定フェーズで許可外のツール呼び出し（許可された
    ものとの同時返却を含む）や解釈不能な応答が返れば、どれも
    実行せず _FinalRetryNeeded を送出して再送へ進む。
    """
    for round_no in range(first_round_no, first_round_no + max_rounds):
        _raise_if_cancelled(is_cancelled)
        remaining = _remaining_or_raise(deadline, monotonic)
        # 一時デバッグ（Issue #472）: フェーズ・ラウンドごとに
        # トレースファイルを分ける。
        body, round_elapsed = call_with_trace_label(
            timed_post_chat, connection, current, stats, tools=tools,
            timeout=remaining, is_cancelled=is_cancelled,
            trace_label=(
                f"consultation-{consultation_id}-{phase}"
                f"-round-{round_no}"))
        message = _message_of(body)
        content = message.get("content")
        tool_calls = message.get("tool_calls")
        source = "structured"
        if not tool_calls:
            try:
                parsed = _parse_text_tool_calls_or_raise(
                    content, consultation_id, round_no,
                    emit_event=emit_event)
            except RuntimeError as e:
                _emit_unparseable_round(
                    consultation_id, round_no, content, round_elapsed,
                    stats, emit_event=emit_event)
                if allowed_names is not None:
                    raise _FinalRetryNeeded(e, count) from e
                raise
            if parsed is None:
                _emit_round(consultation_id, round_no, "structured", 0,
                            content, round_elapsed, stats,
                            emit_event=emit_event)
                _raise_if_cancelled(is_cancelled)
                return _extract_answer(body), count, round_no + 1
            source = "text_healing"
            message = _healed_assistant_message(content, parsed, count)
            tool_calls = message["tool_calls"]
        _emit_round(consultation_id, round_no, source, len(tool_calls),
                    content, round_elapsed, stats, emit_event=emit_event)
        _raise_if_cancelled(is_cancelled)
        _raise_if_disallowed_tool_calls(tool_calls, allowed_names, count)
        current.append(message)
        count = _execute_tool_calls(
            current, tool_calls, consultation_id, count, counter,
            phase=phase, execute_tool=execute_tool,
            is_cancelled=is_cancelled)
    return None, count, first_round_no + max_rounds


def run_with_tools(connection, messages, consultation_id, started,
                   counter=None, stats=None, *, timed_post_chat,
                   execute_tool, emit_event, monotonic, max_tool_rounds,
                   max_final_calculate_rounds, tool_definitions,
                   calculate_tool_definitions, is_cancelled=None):
    """ツール往復付きで実行し (回答, ツール実行回数) を返す。

    フェーズは許可ツール集合と往復上限で切り替わる。通常
    フェーズ（全ツール、上限10回）の後は最終フェーズ
    （calculate のみ、上限10回）へ移り、その上限にも達したら
    ツールなしの確定生成を1回行う。最終・確定フェーズで
    許可外のツール呼び出し等が返れば、実行せずツールなし・
    明示指示付きの再送1回で救済する。

    全体の制限は接続タイムアウトに従い、開始からの deadline を
    各API呼び出しの残り時間として適用する。
    """
    deadline = started + _connection_timeout(connection)
    count = 0
    current = list(messages)

    def run_phase(count, round_no, *, tools, allowed_names, max_rounds,
                  phase):
        return _run_generation_phase(
            connection, current, consultation_id, deadline, stats, count,
            counter, tools=tools, allowed_names=allowed_names,
            max_rounds=max_rounds, first_round_no=round_no, phase=phase,
            timed_post_chat=timed_post_chat, execute_tool=execute_tool,
            emit_event=emit_event, monotonic=monotonic,
            is_cancelled=is_cancelled)

    answer, count, round_no = run_phase(
        count, 1, tools=tool_definitions, allowed_names=None,
        max_rounds=max_tool_rounds, phase="normal")
    if answer is not None:
        return answer, count
    try:
        answer, count, round_no = run_phase(
            count, round_no, tools=calculate_tool_definitions,
            allowed_names={"calculate"},
            max_rounds=max_final_calculate_rounds, phase="final")
        if answer is not None:
            return answer, count
        answer, count, _round_no = run_phase(
            count, round_no, tools=None, allowed_names=set(),
            max_rounds=1, phase="final")
        return answer, count
    except _FinalRetryNeeded as e:
        return _retry_final_generation(
            connection, current, consultation_id, deadline, stats,
            e.count, e.original_error, timed_post_chat=timed_post_chat,
            emit_event=emit_event, monotonic=monotonic,
            is_cancelled=is_cancelled)
