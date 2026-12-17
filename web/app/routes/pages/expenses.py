"""費用画面（/expenses、Issue #117）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.expenses import expense_view
from app.db import db
from app.templating import templates

router = APIRouter()


@router.get("/expenses", response_class=HTMLResponse)
def expenses_page(request: Request):
    with db() as conn:
        view = expense_view(conn)
    return templates.TemplateResponse(request, "expenses.html", view)
