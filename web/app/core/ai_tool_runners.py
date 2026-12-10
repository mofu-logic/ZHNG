"""AI相談ツールの実行ランナーと成否ログ（Issue #420 で分割）。

汎用の1ツール実行（_run_tool）と、read_result／calculate の
実行を置く。イベント記録は呼び出し側から emit_event として
受け取る（差し替え境界は ai_tools 側に残すため。直接呼び出し
では既定の emit_event を使う）。本文・検索結果の内容は
ログに含めない。
"""
from app.core.ai_calculator import evaluate_expression
from app.core.ai_tool_results import format_chunk, get_result
from app.observability import emit_event as _emit_event


def _run_tool(name, arg_key, arg_value, func, consultation_id,
              attempts=None, extra_attrs=None,
              emit_event=_emit_event):
    """1ツールを実行し、成否をイベントに記録して結果文字列を返す。"""

    def _extra():
        # attempts / extra_attrs は実行中に更新されるため、
        # 記録する時点で読み直す
        extra = {}
        if attempts is not None:
            extra["attempts"] = attempts["count"]
        if extra_attrs:
            extra.update(extra_attrs)
        return extra

    try:
        result = func(arg_value)
    except Exception as e:
        reason = f"{e.__class__.__name__}: {e}"
        emit_event(f"ai_tool.{name}", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason, **_extra(), **{arg_key: arg_value})
        return f"エラー: {name} の実行に失敗しました: {reason}"
    emit_event(f"ai_tool.{name}", consultation_id=consultation_id,
               success=True, result_chars=len(result), **_extra(),
               **{arg_key: arg_value})
    return result


def _to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _run_read_result(args, consultation_id,
                     emit_event=_emit_event):
    """保存済み結果を相談スコープ内で分割読み取りする。"""
    result_id = _to_int(args.get("result_id"))
    offset = _to_int(args.get("offset"), 0)
    row = (get_result(consultation_id, result_id)
           if result_id is not None else None)
    if row is None:
        reason = "指定された結果が見つかりません"
        emit_event("ai_tool.read_result", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason, result_id=result_id, offset=offset,
                   result_chars=0)
        return (f"エラー: read_result の実行に失敗しました: {reason}"
                f"（result_id: {result_id}）")
    result = format_chunk(row, offset)
    emit_event("ai_tool.read_result", consultation_id=consultation_id,
               success=True, result_id=int(row["id"]), offset=offset,
               result_chars=len(result))
    return result


def _run_calculate(args, consultation_id, phase=None,
                   emit_event=_emit_event):
    """calculate を実行し、式・成否・理由・結果をイベントに記録する。

    phase が渡された場合はログ属性 phase（"normal"／"final"）に
    記録し、最終フェーズの呼び出しかを判別できるようにする。
    既存属性はそのまま保つ。
    """
    expression = args.get("expression", "")
    phase_attrs = {"phase": phase} if phase is not None else {}
    try:
        result = evaluate_expression(expression)
    except Exception as e:
        reason = f"{e.__class__.__name__}: {e}"
        emit_event("ai_tool.calculate", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason, expression=expression, **phase_attrs)
        return f"エラー: calculate の実行に失敗しました: {reason}"
    emit_event("ai_tool.calculate", consultation_id=consultation_id,
               success=True, result=result, expression=expression,
               **phase_attrs)
    return result
