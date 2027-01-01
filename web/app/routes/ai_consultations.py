"""AI相談のルート（/api/v1/ai-consultations、Issue #75 第2段）。

開始はレコードを作って「回答作成中」で即座に返し、実行は
BackgroundTasks で非同期に行う（既存の /fetch と同じ仕組み）。
回答本文・文脈・APIキーは応答の一部（保存項目）以外では出さず、
ログにも含めない。
"""
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from app.core.ai_consultation import consultation_out, run_consultation
from app.core.ai_context import (
    append_context_values,
    build_context,
    collect_indicator_inputs,
    stock_exists,
)
from app.core.ai_settings import parse_skill_frontmatter
from app.db import db
from app.edinet_financial_items import (
    CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS,
)
from app.observability import emit_event

router = APIRouter()


class ConsultationIn(BaseModel):
    code: str | None = None
    skill_id: int | None = None
    connection_id: int | None = None
    model_connection_id: int | None = None
    request: str | None = None
    wish: str | None = None
    user_request: str | None = None


def _fetch_consultation(conn, consultation_id):
    return conn.execute(
        "SELECT * FROM ai_consultations WHERE id = %s",
        (consultation_id,),
    ).fetchone()


def _fetch_skill_and_connection(conn, skill_id, connection_id):
    skill = conn.execute(
        "SELECT * FROM ai_skills WHERE id = %s", (skill_id,),
    ).fetchone()
    if skill is None:
        raise HTTPException(
            status_code=404, detail="指定されたスキルが見つかりません")
    connection = conn.execute(
        "SELECT * FROM ai_connections WHERE id = %s", (connection_id,),
    ).fetchone()
    if connection is None:
        raise HTTPException(
            status_code=404,
            detail="指定されたモデル接続が見つかりません")
    return skill, connection


def _request_text(payload):
    for value in (payload.request, payload.wish, payload.user_request):
        if value is not None:
            return value
    return ""


@router.post(
    "/api/v1/ai-consultations", status_code=201, tags=["ai-consultations"])
def api_ai_consultations_create(
        payload: ConsultationIn, background: BackgroundTasks):
    # 経過秒数の起点は開始ボタンを押した時点（Issue #472）。
    # 相談作成中の文脈取得の待ちも経過に含めるため、押した時点を
    # 作成時刻として残す。表示・取消・完了の所要時間はすべて
    # この時刻を起点にする。
    pressed_at = datetime.now(timezone.utc)
    code = (payload.code or "").strip().upper()
    connection_id = payload.connection_id or payload.model_connection_id
    with db() as conn:
        if not code or not stock_exists(conn, code):
            raise HTTPException(
                status_code=404,
                detail=f"銘柄コード {code} の銘柄が見つかりません")
        skill, connection = _fetch_skill_and_connection(
            conn, payload.skill_id, connection_id)
        skill_name, _desc = parse_skill_frontmatter(skill["markdown"])
        context = build_context(conn, code)
        # 計算済み指標の入力はDB接続のある間に集める（Issue #472）。
        indicator_inputs = collect_indicator_inputs(conn, code)
    # 決定論的に取れる数値を文脈へ足して控えに残す（Issue #472）。
    # 取得に時間がかかるためDB接続を保持せずに行い、失敗・時間切れ
    # でも不足として明示して相談作成は落とさない。
    # AI相談の文脈には定性情報27項目すべてを最新有報分として
    # 供給する（#993）。スクリーニングの常時文脈は従来7項目。
    # 蓄積書類索引も相談文脈だけに足す（Issue #994）。
    # スクリーニングの常時文脈には入れない。
    context = append_context_values(
        context, code, indicator_inputs=indicator_inputs,
        qualitative_item_keys=
        CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS,
        include_document_index=True)
    with db() as conn:
        row = conn.execute(
            "INSERT INTO ai_consultations(created_at, code, skill_id,"
            " skill_name, skill_markdown, connection_id,"
            " connection_name, model, context, request, status)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " 'running') RETURNING *",
            (pressed_at, code, skill["id"], skill_name,
             skill["markdown"],
             connection["id"], connection["name"], connection["model"],
             context, _request_text(payload)),
        ).fetchone()
        conn.commit()
    emit_event(
        "ai_consultation.started", consultation_id=row["id"], code=code,
        skill_id=skill["id"], connection_id=connection["id"],
    )
    background.add_task(run_consultation, row["id"])
    return consultation_out(row)


@router.get("/api/v1/ai-consultations", tags=["ai-consultations"])
def api_ai_consultations_list(code: str | None = None):
    with db() as conn:
        if code:
            rows = conn.execute(
                "SELECT * FROM ai_consultations WHERE code = %s"
                " ORDER BY id DESC", (code.strip().upper(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM ai_consultations ORDER BY id DESC"
            ).fetchall()
    return [consultation_out(r) for r in rows]


@router.get("/api/v1/ai-consultations/{consultation_id}", tags=["ai-consultations"])
def api_ai_consultations_get(consultation_id: int):
    with db() as conn:
        row = _fetch_consultation(conn, consultation_id)
    if row is None:
        raise HTTPException(status_code=404, detail="consultation not found")
    return consultation_out(row)


@router.post(
    "/api/v1/ai-consultations/{consultation_id}/cancel",
    tags=["ai-consultations"])
def api_ai_consultations_cancel(consultation_id: int):
    """実行中の相談を取り消す（Issue #466）。

    押した時点で「取消」として確定し、回答は捨てる。実行側は
    フェーズ・ラウンドの境目で取消を検知して止まり、結果で
    上書きしない。所要時間は取消までの時間とする。
    """
    with db() as conn:
        row = conn.execute(
            "UPDATE ai_consultations SET status = 'cancelled',"
            " answer = NULL, error = NULL,"
            " elapsed_seconds ="
            " EXTRACT(EPOCH FROM now() - created_at)"
            " WHERE id = %s AND status = 'running' RETURNING *",
            (consultation_id,),
        ).fetchone()
        if row is None:
            existing = _fetch_consultation(conn, consultation_id)
            if existing is None:
                raise HTTPException(
                    status_code=404, detail="consultation not found")
            raise HTTPException(
                status_code=409,
                detail="実行中ではないため、取り消しできませんでした")
        conn.commit()
    emit_event(
        "ai_consultation.cancelled",
        consultation_id=consultation_id, code=row["code"],
    )
    return consultation_out(row)


@router.delete(
    "/api/v1/ai-consultations/{consultation_id}", status_code=204,
    tags=["ai-consultations"])
def api_ai_consultations_delete(consultation_id: int):
    with db() as conn:
        row = _fetch_consultation(conn, consultation_id)
        if row is None:
            raise HTTPException(
                status_code=404, detail="consultation not found")
        if row["status"] == "running":
            raise HTTPException(
                status_code=409,
                detail="回答作成中の相談は削除できません")
        conn.execute(
            "DELETE FROM ai_consultations WHERE id = %s",
            (consultation_id,),
        )
        conn.commit()
    emit_event(
        "ai_consultation.deleted",
        consultation_id=consultation_id, code=row["code"],
    )
    return None
