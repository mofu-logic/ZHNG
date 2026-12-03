"""配当・優待マスタ画面（/master）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.formatting import fnum
from app.routes.serializers import _date_out
from app.templating import templates

router = APIRouter()


@router.get("/master", response_class=HTMLResponse)
def master(request: Request):
    with db() as conn:
        rows = conn.execute(
            """
            SELECT d.*, s.name FROM dividend_benefits d
            LEFT JOIN stocks s ON s.code = d.code ORDER BY d.code
            """
        ).fetchall()
    editor = {
        r["code"]: dict(
            benefit_value=fnum(r["benefit_value"]),
            benefit_desc=r["benefit_desc"],
            judgment_on=_date_out(r["judgment_on"]),
            judgment_note=r["judgment_note"],
            funding_target=bool(r["funding_target"]),
            policy=r["policy"],
        )
        for r in rows
    }
    return templates.TemplateResponse(
        request, "master.html", dict(rows=rows, editor=editor)
    )
