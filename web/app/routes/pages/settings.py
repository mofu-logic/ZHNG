"""設定画面（/settings）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import fetch_service
from app.db import db
from app.services import list_brokers
from app.settings import settings_full_view
from app.templating import templates

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    with db() as conn:
        view = settings_full_view(conn)
        view["brokers"] = list_brokers(conn)
        view["fetch_in_progress"] = fetch_service.fetch_in_progress()
    return templates.TemplateResponse(request, "settings.html", view)
