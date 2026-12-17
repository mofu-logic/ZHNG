"""資産画面（/assets、Issue #117）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.assets import asset_view
from app.db import db
from app.templating import templates

router = APIRouter()


@router.get("/assets", response_class=HTMLResponse)
def assets_page(request: Request):
    with db() as conn:
        view = asset_view(conn)
    return templates.TemplateResponse(request, "assets.html", view)
