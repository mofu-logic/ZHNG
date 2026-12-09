"""AI相談の要望テンプレートのルート（/api/v1/ai-request-templates）。

Issue #376。本文は応答には含めるが、ログには含めない。
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.core.ai_settings import request_template_out
from app.db import db
from app.observability import emit_event

router = APIRouter()


class TemplateIn(BaseModel):
    name: str | None = None
    body: str | None = None


def _require_name_body(payload):
    if not payload.name or not payload.name.strip():
        raise HTTPException(status_code=422, detail="名前を入力してください")
    if not payload.body or not payload.body.strip():
        raise HTTPException(status_code=422, detail="本文を入力してください")


def _get_template_row(conn, template_id):
    return conn.execute(
        "SELECT * FROM ai_request_templates WHERE id = %s", (template_id,)
    ).fetchone()


@router.get("/api/v1/ai-request-templates", tags=["ai-request-templates"])
def api_ai_request_templates_list():
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM ai_request_templates ORDER BY id"
        ).fetchall()
    return [request_template_out(r) for r in rows]


@router.post(
    "/api/v1/ai-request-templates", status_code=201,
    tags=["ai-request-templates"],
)
def api_ai_request_templates_create(payload: TemplateIn):
    _require_name_body(payload)
    with db() as conn:
        row = conn.execute(
            "INSERT INTO ai_request_templates(name, body)"
            " VALUES (%s, %s) RETURNING *",
            (payload.name.strip(), payload.body.strip()),
        ).fetchone()
        conn.commit()
    emit_event(
        "ai_request_template.created",
        template_id=row["id"], name=row["name"],
    )
    return request_template_out(row)


@router.get(
    "/api/v1/ai-request-templates/{template_id}",
    tags=["ai-request-templates"],
)
def api_ai_request_templates_get(template_id: int):
    with db() as conn:
        row = _get_template_row(conn, template_id)
    if row is None:
        raise HTTPException(
            status_code=404, detail="ai request template not found")
    return request_template_out(row)


@router.put(
    "/api/v1/ai-request-templates/{template_id}",
    tags=["ai-request-templates"],
)
def api_ai_request_templates_update(template_id: int, payload: TemplateIn):
    _require_name_body(payload)
    with db() as conn:
        existing = _get_template_row(conn, template_id)
        if existing is None:
            raise HTTPException(
                status_code=404, detail="ai request template not found")
        row = conn.execute(
            "UPDATE ai_request_templates SET name=%s, body=%s"
            " WHERE id=%s RETURNING *",
            (payload.name.strip(), payload.body.strip(), template_id),
        ).fetchone()
        conn.commit()
    emit_event(
        "ai_request_template.updated",
        template_id=row["id"], name=row["name"],
    )
    return request_template_out(row)


@router.delete(
    "/api/v1/ai-request-templates/{template_id}", status_code=204,
    tags=["ai-request-templates"],
)
def api_ai_request_templates_delete(template_id: int):
    with db() as conn:
        existing = _get_template_row(conn, template_id)
        if existing is None:
            raise HTTPException(
                status_code=404, detail="ai request template not found")
        conn.execute(
            "DELETE FROM ai_request_templates WHERE id = %s", (template_id,)
        )
        conn.commit()
    emit_event(
        "ai_request_template.deleted",
        template_id=existing["id"], name=existing["name"],
    )
    return None
