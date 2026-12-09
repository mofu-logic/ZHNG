"""設定画面（/settings）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import fetch_service
from app.db import db
from app.core.ai_settings import connection_out, skill_out, request_template_out
from app.services import list_brokers
from app.settings import settings_full_view
from app.templating import templates

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    with db() as conn:
        view = settings_full_view(conn)
        view["brokers"] = list_brokers(conn)
        view["ai_connections"] = [
            connection_out(r)
            for r in conn.execute(
                "SELECT * FROM ai_connections ORDER BY id"
            ).fetchall()
        ]
        view["ai_skills"] = [
            skill_out(r)
            for r in conn.execute(
                "SELECT * FROM ai_skills ORDER BY id"
            ).fetchall()
        ]
        view["ai_request_templates"] = [
            request_template_out(r)
            for r in conn.execute(
                "SELECT * FROM ai_request_templates ORDER BY id"
            ).fetchall()
        ]
        view["fetch_in_progress"] = fetch_service.fetch_in_progress()
    return templates.TemplateResponse(request, "settings.html", view)
