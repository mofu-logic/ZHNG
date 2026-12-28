"""AIスクリーニングのルート（Issue #667）。

- 要望テンプレート: /api/v1/ai-screening-request-templates
  （個別銘柄の要望テンプレートとは共有しない専用の保存物）
- 実行: /api/v1/ai-screening-runs
  開始は実行を登録して即座に返し、評価は BackgroundTasks で
  表示中の並びの上から順に行う。点数と理由は直近の1回だけ
  保存し（Issue #769）、取得はメモリ上の実行、無ければ保存済み
  の直近1回から引く（core.ai_screening）。
要望本文・理由本文はログに含めない。
"""
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from app.core.ai_screening import (
    ScreeningError,
    cancel_run,
    execute_run,
    get_run,
    start_run,
)
from app.core.ai_screening_table import universe_codes
from app.core.ai_settings import request_template_out
from app.db import db
from app.observability import emit_event

router = APIRouter()


class ScreeningTemplateIn(BaseModel):
    name: str | None = None
    body: str | None = None


class ScreeningRunIn(BaseModel):
    codes: list[str] | None = None
    connection_id: int | None = None
    request: str | None = None


# ------------------------------------------------- 要望テンプレート

def _require_name_body(payload):
    if not payload.name or not payload.name.strip():
        raise HTTPException(status_code=422, detail="名前を入力してください")
    if not payload.body or not payload.body.strip():
        raise HTTPException(status_code=422, detail="本文を入力してください")


def _require_template_row(conn, template_id):
    row = conn.execute(
        "SELECT * FROM ai_screening_request_templates WHERE id = %s",
        (template_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="テンプレートが見つかりませんでした")
    return row


@router.get(
    "/api/v1/ai-screening-request-templates",
    tags=["ai-screening-request-templates"])
def api_screening_templates_list():
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM ai_screening_request_templates ORDER BY id"
        ).fetchall()
    return [request_template_out(r) for r in rows]


@router.post(
    "/api/v1/ai-screening-request-templates", status_code=201,
    tags=["ai-screening-request-templates"])
def api_screening_templates_create(payload: ScreeningTemplateIn):
    _require_name_body(payload)
    with db() as conn:
        row = conn.execute(
            "INSERT INTO ai_screening_request_templates(name, body)"
            " VALUES (%s, %s) RETURNING *",
            (payload.name.strip(), payload.body.strip()),
        ).fetchone()
        conn.commit()
    emit_event(
        "ai_screening_request_template.created",
        template_id=row["id"], name=row["name"])
    return request_template_out(row)


@router.get(
    "/api/v1/ai-screening-request-templates/{template_id}",
    tags=["ai-screening-request-templates"])
def api_screening_templates_get(template_id: int):
    with db() as conn:
        row = _require_template_row(conn, template_id)
    return request_template_out(row)


@router.put(
    "/api/v1/ai-screening-request-templates/{template_id}",
    tags=["ai-screening-request-templates"])
def api_screening_templates_update(
        template_id: int, payload: ScreeningTemplateIn):
    _require_name_body(payload)
    with db() as conn:
        _require_template_row(conn, template_id)
        row = conn.execute(
            "UPDATE ai_screening_request_templates"
            " SET name=%s, body=%s WHERE id=%s RETURNING *",
            (payload.name.strip(), payload.body.strip(), template_id),
        ).fetchone()
        conn.commit()
    emit_event(
        "ai_screening_request_template.updated",
        template_id=row["id"], name=row["name"])
    return request_template_out(row)


@router.delete(
    "/api/v1/ai-screening-request-templates/{template_id}",
    status_code=204, tags=["ai-screening-request-templates"])
def api_screening_templates_delete(template_id: int):
    with db() as conn:
        existing = _require_template_row(conn, template_id)
        conn.execute(
            "DELETE FROM ai_screening_request_templates WHERE id = %s",
            (template_id,))
        conn.commit()
    emit_event(
        "ai_screening_request_template.deleted",
        template_id=existing["id"], name=existing["name"])
    return None


# --------------------------------------------------------------- 実行

def _validated_codes(conn, payload):
    codes = []
    for raw in payload.codes or []:
        code = (raw or "").strip().upper()
        if code and code not in codes:
            codes.append(code)
    if not codes:
        raise HTTPException(
            status_code=422,
            detail="対象の銘柄がありません。フィルタの条件を"
                   "緩めてから、もう一度実行してください")
    known = universe_codes(conn, codes)
    unknown = [code for code in codes if code not in known]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail="保有銘柄でも購入候補でもない銘柄が含まれて"
                   "いるため、実行できませんでした。画面を"
                   "再読み込みしてから、もう一度実行してください")
    return codes


@router.post(
    "/api/v1/ai-screening-runs", status_code=201,
    tags=["ai-screening-runs"])
def api_screening_runs_create(
        payload: ScreeningRunIn, background: BackgroundTasks):
    if not payload.request or not payload.request.strip():
        raise HTTPException(
            status_code=422,
            detail="スクリーニング内容を入力してください。"
                   "スクリーニング内容が評価の観点になります。")
    with db() as conn:
        codes = _validated_codes(conn, payload)
        connection = conn.execute(
            "SELECT id FROM ai_connections WHERE id = %s",
            (payload.connection_id,),
        ).fetchone()
        if connection is None:
            raise HTTPException(
                status_code=404,
                detail="指定されたモデル接続が見つかりませんでした。"
                       "使用するAIを選び直してから、もう一度"
                       "実行してください")
    try:
        run = start_run(codes, payload.connection_id, payload.request)
    except ScreeningError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    background.add_task(execute_run, run["id"])
    return run


@router.get(
    "/api/v1/ai-screening-runs/{run_id}", tags=["ai-screening-runs"])
def api_screening_runs_get(run_id: str):
    run = get_run(run_id)
    if run is None:
        raise HTTPException(
            status_code=404,
            detail="AIスクリーニングの実行が見つかりませんでした")
    return run


@router.post(
    "/api/v1/ai-screening-runs/{run_id}/cancel",
    tags=["ai-screening-runs"])
def api_screening_runs_cancel(run_id: str):
    """実行中のスクリーニングを停止する（Issue #667）。

    現在の銘柄のAI依頼を中断し、残りの銘柄は開始しない。
    完了済みの点数・理由は表に残る。
    """
    try:
        return cancel_run(run_id)
    except ScreeningError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
