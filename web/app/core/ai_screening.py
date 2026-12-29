"""AIスクリーニングの実行（Issue #667）。

表示中の銘柄を上から順に1銘柄ずつAIへ評価させ、点数と理由を
集める。点数と理由は直近の1回だけDBに保存し（履歴は残さない、
core.ai_screening_store）、再読み込み・別タブ・サーバ再起動を
またいで復元する。実行中の進捗確認と停止はメモリ上の実行が
担う。同時に実行できるのは1件まで。

1銘柄のAI依頼は個別AI相談と同じ文脈（固定組み立て＋計算済み
指標等）と固定systemを使い、モデル接続で「Webの情報を参照
する」が有効な場合はツール往復も同じ仕組みを使う。スキルは
使わず、要望が評価の観点になる。停止は個別AI相談と同じく
is_cancelled で生成中の接続を閉じて中断し、残りの銘柄は
開始しない。完了済みの点数・理由は残る。

要望本文・理由本文・APIキーはログに出さない。
"""
import logging
import re
import threading
import time
import uuid

from app.core import ai_screening_store
from app.core.ai_chat_client import (
    ConsultationCancelled,
    _extract_answer,
)
from app.core.ai_chat_client import post_chat as _post_chat
from app.core.ai_consultation_runner import (
    MAX_FINAL_CALCULATE_ROUNDS,
    run_with_tools,
)
from app.core.ai_context import (
    append_context_values,
    build_context,
    collect_indicator_inputs,
)
from app.core.ai_prompt import build_messages
from app.core.ai_settings import effective_max_tool_rounds
from app.core.ai_tool_definitions import (
    CALCULATE_TOOL_DEFINITIONS,
    TOOL_DEFINITIONS,
)
from app.core.ai_tools import execute_tool
from app.db import db
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

logger = logging.getLogger(__name__)

# 実行中の実行は1件まで。メモリ上は直近の1件だけ残し、画面の
# ポーリングと点数ソートが参照できるようにする。保存済みの
# 直近1回は ai_screening_store が持つ。
_RUNS = {}
_LOCK = threading.Lock()

ALREADY_RUNNING_MESSAGE = (
    "AIスクリーニングを実行中です。"
    "終わってからもう一度実行してください。")

_OUTPUT_INSTRUCTION = (
    "## 出力形式\n"
    "次の2部だけを書いてください。前置きや見出しは不要です。\n"
    "点数：<数値>\n"
    "理由：<点数の理由>\n"
    "点数の尺度は要望の指定に従ってください。指定が無い場合は"
    "自分で尺度を決め、理由の冒頭に尺度を明記してください。"
    "他の銘柄と比べられるよう、尺度の意味が分かる理由に"
    "してください。"
)

# 量指定子は所有（possessive）にして、空白と装飾の取り合いによる
# 超線形の後戻りを避ける（Issue #803）。区切り文字・数値とは
# 文字集合が重ならないため、一致する範囲は変わらない。
_SCORE_RE = re.compile(
    r"点数\s*+[*_]*+\s*+[:：]\s*+[*_]*+\s*+([+-]?\d+(?:\.\d+)?)")
_REASON_RE = re.compile(
    r"理由\s*+[*_]*+\s*+[:：]\s*+[*_]*+\s*+(.*)", re.DOTALL)


class ScreeningError(Exception):
    """開始・停止できない理由（HTTPステータスと利用者向け文言）。"""

    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def parse_screening_answer(text):
    """回答から (点数, 理由) を取り出す。

    点数を読み取れない場合は点数を None とし、理由にその旨と
    回答本文を残す（回答を捨てない）。
    """
    body = strip_control_chars(text or "").strip()
    score_match = _SCORE_RE.search(body)
    if score_match is None:
        return None, f"点数を読み取れませんでした：{body}"
    reason_match = _REASON_RE.search(body)
    reason = reason_match.group(1).strip() if reason_match else ""
    if not reason:
        reason = body[score_match.end():].strip(" \n:：")
    return float(score_match.group(1)), reason


def _now_ms():
    return int(time.time() * 1000)


def _public_run(run):
    return {
        "id": run["id"],
        "status": run["status"],
        "total_count": len(run["items"]),
        "done_count": sum(
            1 for item in run["items"]
            if item["status"] in ("succeeded", "failed")),
        "current_code": run["current_code"],
        "error": run["error"],
        "started_epoch_ms": run["started_epoch_ms"],
        "items": [dict(item) for item in run["items"]],
    }


def start_run(codes, connection_id, request):
    """実行を登録して返す。実行中があれば ScreeningError(409)。

    実際の評価は execute_run が行う（ルートが BackgroundTasks
    で回す）。codes の並びが実行順になる。
    """
    with _LOCK:
        if any(run["status"] == "running" for run in _RUNS.values()):
            raise ScreeningError(409, ALREADY_RUNNING_MESSAGE)
        run = {
            "id": uuid.uuid4().hex[:12],
            "status": "running",
            "connection_id": connection_id,
            "request": request,
            "current_code": None,
            "error": None,
            "started_epoch_ms": _now_ms(),
            "cancel_event": threading.Event(),
            "items": [
                {"code": code, "status": "pending", "score": None,
                 "reason": None, "started_epoch_ms": None}
                for code in codes
            ],
        }
        # 開始時点で前回分を置き換える（直近の1回＝いまの実行）。
        # 保存できなければ実行を始めない（保存されない実行を
        # 走らせて、再読み込みで消える形にしない）。
        try:
            ai_screening_store.replace_latest_run(run)
        except Exception:
            logger.exception(
                "AIスクリーニングの直近結果を保存できませんでした")
            raise ScreeningError(
                500, "AIスクリーニングの実行結果を保存できません"
                     "でした。もう一度実行してください。")
        _RUNS.clear()
        _RUNS[run["id"]] = run
    emit_event(
        "ai_screening.started", run_id=run["id"],
        connection_id=connection_id, total_count=len(codes))
    return _public_run(run)


def get_run(run_id):
    """実行の公開形を返す。無ければ None。

    メモリ上に無ければ、保存済みの直近1回と一致する場合だけ
    そちらを返す（サーバ再起動後のポーリング・再表示用）。
    """
    with _LOCK:
        run = _RUNS.get(run_id)
        if run is not None:
            return _public_run(run)
    return ai_screening_store.load_run(run_id)


def latest_run(conn=None):
    """直近の1回の公開形を返す。無ければ None。

    画面の再読み込み・別タブ用。実行中ならメモリ上の実行を
    返して進捗確認と停止に再接続でき、完了後・サーバ再起動後は
    保存済みの直近1回を返す。
    """
    with _LOCK:
        for run in _RUNS.values():
            return _public_run(run)
    return ai_screening_store.load_latest(conn)


def cancel_run(run_id):
    """実行中のスクリーニングを停止する。

    現在の銘柄のAI依頼は is_cancelled 経由で中断され、残りの
    銘柄は開始しない。完了済みの点数・理由は残る。
    """
    with _LOCK:
        run = _RUNS.get(run_id)
        if run is None:
            # 保存済みの直近1回と一致するなら、実行中ではない
            # （完了済み、または再起動で中断が確定した）実行。
            if ai_screening_store.load_run(run_id) is not None:
                raise ScreeningError(
                    409, "実行中ではないため、停止できませんでした")
            raise ScreeningError(
                404, "AIスクリーニングの実行が見つかりませんでした")
        if run["status"] != "running":
            raise ScreeningError(
                409, "実行中ではないため、停止できませんでした")
        run["cancel_event"].set()
        public = _public_run(run)
    emit_event("ai_screening.cancel_requested", run_id=run_id)
    return public


def _screening_messages(context, request, tools_enabled,
                        max_tool_rounds=None):
    # 固定system・ツール案内はAI相談と共有し、スキルが無い形で
    # 組み立てる（Issue #857）。出力形式は要望の後ろに付ける。
    messages = build_messages(
        "", context, request, tools_enabled=tools_enabled,
        max_tool_rounds=max_tool_rounds)
    user = messages[1]["content"]
    messages[1]["content"] = (
        f"{user}\n\n{_OUTPUT_INSTRUCTION}" if user
        else _OUTPUT_INSTRUCTION)
    return messages


def _evaluate_stock(code, connection, request, is_cancelled):
    """1銘柄をAIに評価させ、(点数, 理由) を返す。"""
    with db() as conn:
        context = build_context(conn, code)
        indicator_inputs = collect_indicator_inputs(conn, code)
    context = append_context_values(
        context, code, indicator_inputs=indicator_inputs)
    if is_cancelled():
        raise ConsultationCancelled("取り消されました")
    tools_enabled = bool(connection.get("tools_enabled"))
    max_tool_rounds = effective_max_tool_rounds(
        connection.get("max_tool_rounds"))
    messages = _screening_messages(
        context, request, tools_enabled,
        max_tool_rounds=max_tool_rounds)
    if tools_enabled:
        def timed_post_chat(conn, msgs, stats, tools=None,
                            timeout=None, is_cancelled=None,
                            trace_label=None):
            started = time.monotonic()
            body = _post_chat(
                conn, msgs, tools=tools, timeout=timeout,
                is_cancelled=is_cancelled)
            return body, time.monotonic() - started

        answer, _count = run_with_tools(
            connection, messages, None, time.monotonic(),
            timed_post_chat=timed_post_chat,
            execute_tool=lambda name, args, consultation_id=None,
            phase=None: execute_tool(
                name, args, consultation_id=None, phase=phase),
            emit_event=emit_event,
            monotonic=time.monotonic,
            max_tool_rounds=max_tool_rounds,
            max_final_calculate_rounds=MAX_FINAL_CALCULATE_ROUNDS,
            tool_definitions=TOOL_DEFINITIONS,
            calculate_tool_definitions=CALCULATE_TOOL_DEFINITIONS,
            is_cancelled=is_cancelled,
        )
    else:
        body = _post_chat(
            connection, messages, is_cancelled=is_cancelled)
        answer = _extract_answer(body)
    if is_cancelled():
        raise ConsultationCancelled("取り消されました")
    return parse_screening_answer(answer)


def execute_run(run_id, evaluate=None):
    """登録済みの実行を上から順に評価する。

    evaluate は差し替え境界（テスト用）で、(code, is_cancelled)
    を受け取り (点数, 理由) を返す。1銘柄の失敗では全体を
    止めず、理由欄に失敗理由を残して次へ進む。実行開始時の
    DB取得など全体の失敗では、実行を失敗として確定させる
    （running のまま固着させない。保有株のニュース
    ai_ir_check.run_ir_check と同じ形）。
    """
    with _LOCK:
        run = _RUNS.get(run_id)
    if run is None:
        return
    try:
        _execute_run(run, evaluate)
    except Exception as e:
        reason = strip_control_chars(str(e)) or e.__class__.__name__
        logger.exception(
            "AIスクリーニングの実行に失敗しました run_id=%s", run_id)
        _finish_run(run, "failed", (
            f"AIスクリーニングを実行できませんでした（{reason}）。"
            "接続を確認して、もう一度実行してください。"))
        emit_event(
            "ai_screening.failed", severity="ERROR",
            run_id=run_id, reason=reason)


def _execute_run(run, evaluate):
    run_id = run["id"]
    is_cancelled = run["cancel_event"].is_set
    if evaluate is None:
        with db() as conn:
            connection = conn.execute(
                "SELECT * FROM ai_connections WHERE id = %s",
                (run["connection_id"],),
            ).fetchone()
        if connection is None:
            raise RuntimeError(
                "モデル接続が削除されています。設定画面でモデル接続を"
                "確認してから、もう一度実行してください。")

        def evaluate(code, cancelled):
            return _evaluate_stock(
                code, connection, run["request"], cancelled)

    cancelled = False
    for item in run["items"]:
        if is_cancelled():
            cancelled = True
            break
        with _LOCK:
            run["current_code"] = item["code"]
            item["status"] = "running"
            item["started_epoch_ms"] = _now_ms()
        try:
            score, reason = evaluate(item["code"], is_cancelled)
        except ConsultationCancelled:
            with _LOCK:
                item["status"] = "cancelled"
            _save_item(run_id, item)
            cancelled = True
            break
        except Exception as e:
            reason = strip_control_chars(str(e)) or e.__class__.__name__
            with _LOCK:
                item["status"] = "failed"
                item["score"] = None
                item["reason"] = f"AIの評価に失敗しました：{reason}"
            _save_item(run_id, item)
            emit_event(
                "ai_screening.item_failed", severity="ERROR",
                run_id=run_id, code=item["code"], reason=reason)
            continue
        with _LOCK:
            item["status"] = "succeeded"
            item["score"] = score
            item["reason"] = strip_control_chars(reason)
        _save_item(run_id, item)
    _finish_run(run, "cancelled" if cancelled else "succeeded")
    emit_event(
        "ai_screening.cancelled" if cancelled
        else "ai_screening.completed",
        run_id=run_id,
        done_count=_public_run(run)["done_count"],
        total_count=len(run["items"]))


def _save_item(run_id, item):
    """銘柄1件の結果を保存する。保存失敗で実行自体は止めない。

    メモリ上の結果は画面に出続けるため、保存失敗はログに残して
    次の銘柄へ進む（DB障害時は画面自体も使えない）。
    """
    try:
        ai_screening_store.save_item(run_id, dict(item))
    except Exception:
        logger.exception(
            "AIスクリーニングの結果を保存できませんでした"
            " run_id=%s code=%s", run_id, item["code"])


def _finish_run(run, status, error=None):
    with _LOCK:
        run["status"] = status
        run["current_code"] = None
        run["error"] = error
    try:
        ai_screening_store.save_finish(run["id"], status, error)
    except Exception:
        logger.exception(
            "AIスクリーニングの終了状態を保存できませんでした"
            " run_id=%s", run["id"])
