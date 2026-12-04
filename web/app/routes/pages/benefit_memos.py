"""優待メモ画面（/benefit-memos）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.routes.serializers import _benefit_memo_out
from app.services import (
    BENEFIT_MEMO_FIELDS,
    benefit_deadline_alerts,
    list_benefit_memo_rows,
)
from app.settings import app_config
from app.templating import templates

router = APIRouter()


@router.get("/benefit-memos", response_class=HTMLResponse)
def benefit_memos_page(request: Request):
    with db() as conn:
        rows = [_benefit_memo_out(r) for r in list_benefit_memo_rows(conn)]
        deadline_alerts = benefit_deadline_alerts(
            conn, app_config(conn)["benefit_deadline_alert_days"]
        )
    editor = {
        r["code"]: {
            **{field: r[field] for field in BENEFIT_MEMO_FIELDS},
            "benefit_status": r["benefit_status"],
        }
        for r in rows
    }
    return templates.TemplateResponse(
        request, "benefit_memos.html",
        dict(rows=rows, editor=editor, deadline_alerts=deadline_alerts),
    )
