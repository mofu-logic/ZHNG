"""AI相談ツールの実行ランナーと成否ログ（Issue #420 で分割）。

汎用の1ツール実行（_run_tool）と、read_result／calculate／
get_jgb_10y_yield の
実行を置く。イベント記録は呼び出し側から emit_event として
必ず受け取る（差し替え境界は ai_tools 側に残すため。既定引数で
import 時点の関数を捕捉すると、ファサード経由の差し替えが
直接呼び出しで静かに無効になる）。本文・検索結果の内容は
ログに含めない。
"""
from app.core.ai_calculator import evaluate_expression
from app.core.ai_edinet_documents import (
    get_accumulated_document, search_accumulated_documents)
from app.core.ai_edinet_financials import fetch_financial_series
from app.core.ai_jgb_yield import fetch_latest_jgb_10y_yield
from app.core.ai_tool_results import format_chunk, get_result
from app.edinet_financial_items import (
    CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS,
)


def _run_tool(name, arg_key, arg_value, func, consultation_id,
              attempts=None, extra_attrs=None, *, emit_event):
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


def _run_read_result(args, consultation_id, *, emit_event):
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


def _run_calculate(args, consultation_id, phase=None, *,
                   emit_event):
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

def _run_jgb_yield(consultation_id, *, emit_event):
    """日本国債10年利回りを取得し、成否を記録して文字列で返す。"""
    try:
        result = fetch_latest_jgb_10y_yield()
    except Exception as e:
        reason = f"{e.__class__.__name__}: {e}"
        emit_event("ai_tool.get_jgb_10y_yield", severity="ERROR",
                   consultation_id=consultation_id, success=False,
                   reason=reason)
        return (
            "日本国債10年利回りを取得できませんでした。"
            f"理由: {reason}。"
            "この情報は不足として明示し、推測で補わないでください。")
    reference_date = result["reference_date"].isoformat()
    out = (
        f"日本国債10年利回り: {result['yield_percent']:.3f}%"
        f"（基準日: {reference_date}、"
        f"出典: 財務省「国債金利情報」 {result['source_url']}）")
    emit_event("ai_tool.get_jgb_10y_yield",
               consultation_id=consultation_id, success=True,
               result_chars=len(out), reference_date=reference_date,
               yield_percent=result["yield_percent"],
               source_url=result["source_url"],
               fallback=result["fallback"])
    return out


def _run_edinet_financial_series(args, consultation_id, *, emit_event):
    """開示書類の財務系列を取得し、成否を記録して文字列で返す。

    準備中・更新中・対応できない会計基準・対象書類なしは、相談を
    失敗にしないため成功として記録し、取得不可・抽出失敗・銘柄コード不正は
    ERRORとして記録する。本文（財務系列）はログに含めない。
    """
    # 文脈に無い場合の補完用として、拡張項目も取得できる形に
    # する（#993）。常時文脈の範囲とは分けて扱う。
    result = fetch_financial_series(
        args.get("stock_code", ""),
        qualitative_item_keys=
        CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS)
    text = result["text"]
    attrs = {"consultation_id": consultation_id,
             "stock_code": result["stock_code"],
             "status": result["status"]}
    if result["status"] in ("ok", "stale", "pending", "unsupported",
                            "no_documents"):
        emit_event("ai_tool.get_edinet_financial_series",
                   success=True, result_chars=len(text), **attrs)
    else:
        emit_event("ai_tool.get_edinet_financial_series",
                   severity="ERROR", success=False,
                   reason=result["reason"], **attrs)
    return text


def _run_document_tool(name, result, consultation_id, success_statuses,
                       *, emit_event, extra_attrs=None):
    """蓄積書類ツールの成否を記録する。本文・検索結果・書類説明は
    ログに含めない。一致なし・未蓄積は不足の明示として成功に
    記録し、不正・取得不可・見つからない場合は ERROR とする。"""
    text = result["text"]
    attrs = {"consultation_id": consultation_id,
             "stock_code": result["stock_code"],
             "status": result["status"],
             "result_chars": len(text)}
    if extra_attrs:
        attrs.update(extra_attrs)
    if result["status"] in success_statuses:
        emit_event(f"ai_tool.{name}", success=True, **attrs)
    else:
        emit_event(f"ai_tool.{name}", severity="ERROR",
                   success=False, reason=result["reason"], **attrs)
    return text


def _run_search_edinet_documents(args, consultation_id, *, emit_event):
    result = search_accumulated_documents(
        args.get("stock_code", ""), args.get("query", ""),
        doc_type_code=args.get("doc_type_code"))
    return _run_document_tool(
        "search_edinet_documents", result, consultation_id,
        ("ok", "no_matches"), emit_event=emit_event)


def _run_get_edinet_document(args, consultation_id, *, emit_event):
    offset = args.get("offset", 0)
    result = get_accumulated_document(
        args.get("stock_code", ""), args.get("doc_id", ""),
        offset=0 if offset is None else offset)
    return _run_document_tool(
        "get_edinet_document", result, consultation_id,
        ("ok", "not_stored"), emit_event=emit_event,
        extra_attrs={"doc_id": args.get("doc_id", "")})
