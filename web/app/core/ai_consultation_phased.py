"""AI相談のフェーズ分離実行（計画→収集→計算→執筆、Issue #407）。

従来の実行形（通常→最終→再送）は ai_consultation_runner に
残し、段階分離の制御だけをここに置く。1フェーズの生成・再送
救済・ラウンド記録は runner の部品を再利用する。回答本文・
計画・収集結果・計算結果はログに出さず、段階の遷移だけを
記録する。

フェーズごとに文脈を新しくし、成果物（計画・収集結果・
計算結果）は必要なフェーズにだけ見せる（Issue #472）。
system はフェーズごとに組み替える。スキルは全文を渡す。
"""
from app.core.ai_chat_client import _connection_timeout
from app.core.ai_consultation_runner import (
    _FinalRetryNeeded,
    _raise_if_cancelled,
    _retry_final_generation,
    _run_generation_phase,
)
from app.core.ai_prompt import build_phase_messages


def _calculation_lines(calculations, notes):
    """計算の一覧（式と結果）と不足の注記を1つの控え文にする。"""
    lines = list(calculations)
    if not lines:
        lines.append("（計算は実行されませんでした）")
    lines.extend(notes)
    return "\n".join(lines)


def run_phased(connection, inputs, consultation_id, started,
               counter=None, stats=None, *, timed_post_chat,
               execute_tool, emit_event, monotonic, max_tool_rounds,
               max_final_calculate_rounds, tool_definitions,
               calculate_tool_definitions, tools_enabled=True,
               on_phase=None, on_plan=None, on_collected=None,
               on_calculations=None, is_cancelled=None):
    """計画→収集→計算→執筆の段階に分けて実行する（Issue #407）。

    inputs は skill_markdown／context／request を持つ辞書。
    計画と執筆はツールなし、収集は全ツール（Web参照が無効な
    接続ではツールなし）、計算は calculate のみ。各フェーズの
    文脈は新しく組み立て、成果物は必要な分だけ見せる
    （Issue #472）。ゲートは計画項目との照合と不足の明示を
    指示で求め、アプリ側では機械的に分かる不足（往復上限
    到達・計算未実行）を不足として記録し、執筆の文脈にも
    明示して次へ進む。執筆で許可外のツール呼び出し等が
    返れば従来の再送救済へ進み、それより前のフェーズでは
    失敗として確定させる。実行された calculate の式と結果は
    on_calculations で控えへ渡す。
    """
    deadline = started + _connection_timeout(connection)
    count = 0
    calculations = []
    notes = []
    skill = inputs.get("skill_markdown") or ""
    context = inputs.get("context") or ""
    request = inputs.get("request") or ""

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

    def run_phase(messages, count, round_no, *, tools, allowed_names,
                  max_rounds, phase):
        return _run_generation_phase(
            connection, messages, consultation_id, deadline, stats,
            count, counter, tools=tools, allowed_names=allowed_names,
            max_rounds=max_rounds, first_round_no=round_no,
            phase=phase, timed_post_chat=timed_post_chat,
            execute_tool=recording_execute_tool,
            emit_event=emit_event, monotonic=monotonic,
            is_cancelled=is_cancelled)

    def begin_phase(phase):
        _raise_if_cancelled(is_cancelled)
        emit_event(
            "ai_consultation.phase", consultation_id=consultation_id,
            phase=phase)
        if on_phase is not None:
            on_phase(phase)

    def run_early_phase(messages, count, round_no, **kwargs):
        """執筆より前のフェーズ。再送救済には進まず失敗させる。"""
        try:
            return run_phase(messages, count, round_no, **kwargs)
        except _FinalRetryNeeded as e:
            raise e.original_error from e

    def messages_for(phase, **artifacts):
        return build_phase_messages(
            phase, skill, context, request,
            tools_enabled=tools_enabled, **artifacts)

    # フェーズ0（計画）：ツールなしで1回生成する。
    begin_phase("planning")
    plan, count, round_no = run_early_phase(
        messages_for("planning"), count, 1, tools=None,
        allowed_names=set(), max_rounds=1, phase="planning")
    if on_plan is not None:
        on_plan(plan)

    # 収集：全ツール（Web参照が無効ならツールなしで1回）。
    begin_phase("collecting")
    if tools_enabled:
        collected, count, round_no = run_early_phase(
            messages_for("collecting", plan=plan), count, round_no,
            tools=tool_definitions, allowed_names=None,
            max_rounds=max_tool_rounds, phase="collecting")
    else:
        collected, count, round_no = run_early_phase(
            messages_for("collecting", plan=plan), count, round_no,
            tools=None, allowed_names=set(), max_rounds=1,
            phase="collecting")
    if collected is None:
        collected = ("不足：収集の往復上限に達したため、計画の"
                     "調査項目をすべて確認できていません。")
        notes.append(collected)
    if on_collected is not None:
        on_collected(collected)

    # 計算：calculate のみ。
    begin_phase("calculating")
    before = len(calculations)
    summary, count, round_no = run_early_phase(
        messages_for("calculating", plan=plan, collected=collected),
        count, round_no, tools=calculate_tool_definitions,
        allowed_names={"calculate"},
        max_rounds=max_final_calculate_rounds, phase="calculating")
    if summary is None:
        notes.append(
            "不足：計算の往復上限に達したため、計画の計算項目を"
            "すべて終えられていません。")
    if len(calculations) == before:
        notes.append(
            "不足：計算フェーズで計算が1件も実行されませんでした。")
    calculation_text = _calculation_lines(calculations, notes)
    if summary:
        calculation_text = summary + "\n" + calculation_text
    if on_calculations is not None:
        on_calculations(calculation_text)

    # 執筆：ツールなし。許可外の応答は再送救済へ進む。
    begin_phase("writing")
    write_messages = messages_for(
        "writing", plan=plan, collected=collected,
        calculation_text=calculation_text)
    try:
        answer, count, _round_no = run_phase(
            write_messages, count, round_no, tools=None,
            allowed_names=set(), max_rounds=1, phase="writing")
        return answer, count
    except _FinalRetryNeeded as e:
        return _retry_final_generation(
            connection, write_messages, consultation_id, deadline,
            stats, e.count, e.original_error,
            timed_post_chat=timed_post_chat, emit_event=emit_event,
            monotonic=monotonic, is_cancelled=is_cancelled)
