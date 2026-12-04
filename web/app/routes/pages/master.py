"""配当・優待マスタ画面（/master）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.formatting import fnum
from app.templating import templates

router = APIRouter()

_TRUTHY = ("1", "true", "on", "yes")


def _filter_flag(request, name):
    return (request.query_params.get(name) or "").lower() in _TRUTHY


@router.get("/master", response_class=HTMLResponse)
def master(request: Request):
    dividend_only = _filter_flag(request, "dividend_only")
    benefit_only = _filter_flag(request, "benefit_only")
    held_only = _filter_flag(request, "held_only")
    where = []
    if dividend_only:
        where.append("COALESCE(d.dividend_forecast, 0) > 0")
    if benefit_only:
        where.append("b.benefit_status = 'あり'")
    if held_only:
        where.append(
            "EXISTS (SELECT 1 FROM holdings h WHERE h.code = d.code)"
        )
    sql = (
        "SELECT d.code, d.dividend_forecast, d.dividend_auto,"
        " d.created_on, s.name, b.benefit_value, b.benefit_desc,"
        " b.benefit_status FROM dividend_benefits d"
        " LEFT JOIN stocks s ON s.code = d.code"
        " LEFT JOIN benefits b ON b.code = d.code"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY d.code"
    with db() as conn:
        rows = conn.execute(sql).fetchall()
    editor = {
        r["code"]: dict(
            benefit_value=fnum(r["benefit_value"]),
            benefit_desc=r["benefit_desc"],
            benefit_status=r["benefit_status"] or "未設定",
        )
        for r in rows
    }
    return templates.TemplateResponse(
        request, "master.html",
        dict(rows=rows, editor=editor,
             dividend_only=dividend_only, benefit_only=benefit_only,
             held_only=held_only,
             filtered=dividend_only or benefit_only or held_only),
    )
