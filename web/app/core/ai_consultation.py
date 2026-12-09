"""AI相談の実行と表示データ（Issue #75 第2段）。

プロンプトの組み立て、OpenAI互換 API への実行、相談レコードの
応答変換と画面用データを置く。文脈の組み立ては
core/ai_context.py、HTTP の扱いは routes/ai_consultations.py と
routes/pages/ai_consultation.py 側にある。回答本文・文脈・
APIキーはログに出さない。
"""
import logging
import time

import httpx

from app.core.ai_settings import (
    DEFAULT_TIMEOUT_SECONDS,
    parse_skill_frontmatter,
    request_template_out,
)
from app.db import db
from app.observability import emit_event

logger = logging.getLogger(__name__)

BASE_INSTRUCTION = (
    "あなたは株式の分析を支援するアシスタントです。"
    "回答はMarkdownで記述すること。"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて回答し、"
    "文脈に無い事実を創作しないこと。"
)

STATUS_LABELS = {
    "running": "回答作成中",
    "succeeded": "完了",
    "failed": "失敗",
}

# ---------------------------------------------------------------- プロンプトと実行

def build_messages(skill_markdown, context, request):
    """ベース指示 → スキル本文 → 文脈 → 要望 の順に組み立てる。"""
    user_parts = [skill_markdown, context]
    if request and request.strip():
        user_parts.append(f"## 要望\n{request.strip()}")
    return [
        {"role": "system", "content": BASE_INSTRUCTION},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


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


def _call_chat_completions(connection, messages):
    url = connection["endpoint"].rstrip("/") + "/chat/completions"
    headers = {}
    if connection["api_key"]:
        headers["Authorization"] = f"Bearer {connection['api_key']}"
    # connection は dict／DB行（dict_row）で、いずれも .get を持つ。
    raw_timeout = connection.get("timeout_seconds")
    timeout = (
        float(raw_timeout) if raw_timeout is not None
        else float(DEFAULT_TIMEOUT_SECONDS)
    )
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                url,
                json={"model": connection["model"], "messages": messages},
                headers=headers,
            )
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
    return _extract_answer(body)


def _finish(conn, consultation_id, status, answer, error, elapsed):
    conn.execute(
        "UPDATE ai_consultations SET status=%s, answer=%s, error=%s,"
        " elapsed_seconds=%s WHERE id=%s",
        (status, answer, error, elapsed, consultation_id),
    )
    conn.commit()


def _finish_failed(consultation_id, reason, elapsed):
    """失敗の確定を試みる。確定自体の失敗で実行を止めないが、
    確定できなかった事実は ERROR ログに残す（痕跡なく running の
    まま残ることを防ぐ）。"""
    try:
        with db() as conn:
            _finish(conn, consultation_id, "failed", None, reason, elapsed)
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


def run_consultation(consultation_id):
    """相談を非同期に実行し、成功・失敗いずれかに必ず確定させる。"""
    started = time.monotonic()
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
        if connection is None:
            raise RuntimeError("モデル接続が削除されています")
        messages = build_messages(
            row["skill_markdown"], row["context"], row["request"])
        answer = _call_chat_completions(connection, messages)
        elapsed = time.monotonic() - started
        with db() as conn:
            _finish(conn, consultation_id, "succeeded", answer, None, elapsed)
        emit_event(
            "ai_consultation.completed",
            consultation_id=consultation_id, code=row["code"],
            elapsed_seconds=round(elapsed, 3),
        )
    except Exception as e:
        elapsed = time.monotonic() - started
        reason = str(e) or e.__class__.__name__
        _finish_failed(consultation_id, reason, elapsed)
        emit_event(
            "ai_consultation.failed", severity="ERROR",
            consultation_id=consultation_id, reason=reason,
        )


# ---------------------------------------------------------------- 応答変換と画面用データ

def consultation_out(row):
    created = row["created_at"]
    return {
        "id": row["id"],
        "created_at": created.isoformat() if created else None,
        "code": row["code"],
        "skill_id": row["skill_id"],
        "skill_name": row["skill_name"],
        "skill_markdown": row["skill_markdown"],
        "connection_id": row["connection_id"],
        "connection_name": row["connection_name"],
        "model": row["model"],
        "context": row["context"],
        "request": row["request"],
        "answer": row["answer"],
        "elapsed_seconds": row["elapsed_seconds"],
        "status": row["status"],
        "error": row["error"],
        "failure_reason": row["error"],
    }


def _display_row(row):
    d = dict(row)
    created = row["created_at"]
    d["created_at_text"] = (
        created.strftime("%Y-%m-%d %H:%M") if created else "―")
    d["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
    elapsed = row["elapsed_seconds"]
    d["elapsed_text"] = f"{elapsed:.1f}秒" if elapsed is not None else "―"
    return d


def load_ai_section(conn, code):
    """銘柄詳細画面のAI相談の節に渡すデータ。"""
    connections = [
        dict(r) for r in conn.execute(
            "SELECT id, name, model FROM ai_connections ORDER BY id"
        ).fetchall()
    ]
    skills = []
    for r in conn.execute(
            "SELECT * FROM ai_skills ORDER BY id").fetchall():
        name, description = parse_skill_frontmatter(r["markdown"])
        skills.append(
            {"id": r["id"], "name": name, "description": description})
    request_templates = [
        request_template_out(r) for r in conn.execute(
            "SELECT * FROM ai_request_templates ORDER BY id"
        ).fetchall()
    ]
    consultations = [
        _display_row(r) for r in conn.execute(
            "SELECT * FROM ai_consultations WHERE code = %s"
            " ORDER BY id DESC", (code,),
        ).fetchall()
    ]
    return dict(
        ai_connections=connections, ai_skills=skills,
        ai_request_templates=request_templates,
        ai_consultations=consultations,
        ai_has_running=any(
            c["status"] == "running" for c in consultations),
    )


def load_consultation_display(conn, consultation_id):
    row = conn.execute(
        "SELECT * FROM ai_consultations WHERE id = %s",
        (consultation_id,),
    ).fetchone()
    if row is None:
        return None
    stock = conn.execute(
        "SELECT name FROM stocks WHERE code = %s", (row["code"],),
    ).fetchone()
    d = _display_row(row)
    d["stock_name"] = stock["name"] if stock else row["code"]
    return d
