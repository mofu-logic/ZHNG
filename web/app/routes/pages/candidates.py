"""購入候補画面（/candidates）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.routes.serializers import _candidate_out
from app.services import list_candidate_rows
from app.settings import app_config
from app.templating import templates

router = APIRouter()


@router.get("/candidates", response_class=HTMLResponse)
def candidates_page(request: Request):
    with db() as conn:
        rows = [_candidate_out(r) for r in list_candidate_rows(conn)]
        confirm_dialogs_enabled = app_config(conn)["confirm_dialogs_enabled"]
    editor = {
        r["code"]: dict(policy=r["policy"], memo=r["memo"],
                        target_price=r["target_price"])
        for r in rows
    }
    return templates.TemplateResponse(
        request, "candidates.html",
        dict(rows=rows, editor=editor,
             confirm_dialogs_enabled=confirm_dialogs_enabled),
    )
