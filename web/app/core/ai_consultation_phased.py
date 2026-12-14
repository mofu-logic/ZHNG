"""AI相談のフェーズ分離実行（計画→収集→計算→執筆、Issue #407）。

従来の実行形（通常→最終→再送）は ai_consultation_runner に
残し、段階分離の制御だけをここに置く。1フェーズの生成・再送
救済・ラウンド記録は runner の部品を再利用する。回答本文・
計画・計算結果はログに出さず、段階の遷移だけを記録する。
"""
from app.core.ai_chat_client import _connection_timeout
from app.core.ai_consultation_runner import (
    _FinalRetryNeeded,
    _raise_if_cancelled,
    _retry_final_generation,
    _run_generation_phase,
)
from app.core.ai_prompt import (
    PLAN_INSTRUCTION,
    PLAN_SYSTEM_INSTRUCTION,
    calculate_instruction,
    collect_instruction,
    write_instruction,
)


def _calculation_lines(calculations, notes):
    """計算の一覧（式と結果）と不足の注記を1つの控え文にする。"""
    lines = list(calculations)
    if not lines:
        lines.append("（計算は実行されませんでした）")
    lines.extend(notes)
    return "\n".join(lines)


def run_phased(connection, messages, consultation_id, started,
               counter=None, stats=None, *, timed_post_chat,
               execute_tool, emit_event, monotonic, max_tool_rounds,
               max_final_calculate_rounds, tool_definitions,
               calculate_tool_definitions, tools_enabled=True,
               on_phase=None, on_plan=None, on_calculations=None,
               is_cancelled=None):
    """計画→収集→計算→執筆の段階に分けて実行する（Issue #407）。

    計画と執筆はツールなし、収集は全ツール（Web参照が無効な
    接続ではツールなし）、計算は calculate のみ。各フェーズの
    ゲートは計画項目との照合と不足の明示を指示で求め、アプリ側
    では機械的に分かる不足（往復上限到達・計算未実行）を不足と
    して記録し、執筆の文脈にも明示して次へ進む。執筆で許可外の
    ツール呼び出し等が返れば従来の再送救済へ進み、それより前の
    フェーズでは失敗として確定させる。実行された calculate の
    式と結果は on_calculations で控えへ渡す。回答本文・計画・
    計算結果はログに出さず、段階の遷移だけを記録する。
    """
    deadline = started + _connection_timeout(connection)
    count = 0
    current = list(messages)
    calculations = []
    notes = []

    def recording_execute_tool(name, arguments, consultation_id=None,
                               phase=None):
        result = execute_tool(
            name, arguments, consultation_id=consultation_id,
            phase=phase)
        if name == "calculate":
            expression = str(
                (arguments or {}).get("expression", ""))[:500]
            calculations.append(f"{expression} = {result}")
            if on_calculations is not None:
                on_calculations(_calculation_lines(calculations, notes))
        return result

    def run_phase(count, round_no, *, tools, allowed_names, max_rounds,
                  phase):
        return _run_generation_phase(
            connection, current, consultation_id, deadline, stats, count,
            counter, tools=tools, allowed_names=allowed_names,
            max_rounds=max_rounds, first_round_no=round_no, phase=phase,
            timed_post_chat=timed_post_chat,
            execute_tool=recording_execute_tool, emit_event=emit_event,
            monotonic=monotonic, is_cancelled=is_cancelled)

    def begin_phase(phase):
        _raise_if_cancelled(is_cancelled)
        emit_event(
            "ai_consultation.phase", consultation_id=consultation_id,
            phase=phase)
        if on_phase is not None:
            on_phase(phase)

    def run_early_phase(count, round_no, **kwargs):
        """執筆より前のフェーズ。再送救済には進まず失敗させる。"""
        try:
            return run_phase(count, round_no, **kwargs)
        except _FinalRetryNeeded as e:
            raise e.original_error from e

    # フェーズ0（計画）：ツールなしで1回生成する。system は
    # 計画専用に差し替え、ツール案内と最終回答の指示を外す
    # （Issue #466）。収集以降では元の system に戻す。
    begin_phase("planning")
    original_system = (
        current[0] if current and current[0].get("role") == "system"
        else None)
    plan_system = {"role": "system",
                   "content": PLAN_SYSTEM_INSTRUCTION}
    if original_system is not None:
        current[0] = plan_system
    else:
        current.insert(0, plan_system)
    current.append({"role": "user", "content": PLAN_INSTRUCTION})
    try:
        plan, count, round_no = run_early_phase(
            count, 1, tools=None, allowed_names=set(), max_rounds=1,
            phase="planning")
    finally:
        if original_system is not None:
            current[0] = original_system
        else:
            current.pop(0)
    current.append({"role": "assistant", "content": plan})
    if on_plan is not None:
        on_plan(plan)

    # 収集：全ツール（Web参照が無効ならツールなしで1回）。
    begin_phase("collecting")
    current.append(
        {"role": "user", "content": collect_instruction(plan)})
    if tools_enabled:
        collected, count, round_no = run_early_phase(
            count, round_no, tools=tool_definitions,
            allowed_names=None, max_rounds=max_tool_rounds,
            phase="collecting")
    else:
        collected, count, round_no = run_early_phase(
            count, round_no, tools=None, allowed_names=set(),
            max_rounds=1, phase="collecting")
    if collected is None:
        note = ("不足：収集の往復上限に達したため、計画の調査項目を"
                "すべて確認できていません。")
        notes.append(note)
        current.append({"role": "user", "content": note})
    else:
        current.append({"role": "assistant", "content": collected})

    # 計算：calculate のみ。
    begin_phase("calculating")
    current.append(
        {"role": "user", "content": calculate_instruction(plan)})
    before = len(calculations)
    summary, count, round_no = run_early_phase(
        count, round_no, tools=calculate_tool_definitions,
        allowed_names={"calculate"},
        max_rounds=max_final_calculate_rounds, phase="calculating")
    if summary is None:
        notes.append(
            "不足：計算の往復上限に達したため、計画の計算項目を"
            "すべて終えられていません。")
    else:
        current.append({"role": "assistant", "content": summary})
    if len(calculations) == before:
        notes.append(
            "不足：計算フェーズで計算が1件も実行されませんでした。")
    calculation_text = _calculation_lines(calculations, notes)
    if on_calculations is not None:
        on_calculations(calculation_text)

    # 執筆：ツールなし。許可外の応答は再送救済へ進む。
    begin_phase("writing")
    current.append({"role": "user", "content": write_instruction(
        plan, calculation_text)})
    try:
        answer, count, _round_no = run_phase(
            count, round_no, tools=None, allowed_names=set(),
            max_rounds=1, phase="writing")
        return answer, count
    except _FinalRetryNeeded as e:
        return _retry_final_generation(
            connection, current, consultation_id, deadline, stats,
            e.count, e.original_error, timed_post_chat=timed_post_chat,
            emit_event=emit_event, monotonic=monotonic,
            is_cancelled=is_cancelled)
