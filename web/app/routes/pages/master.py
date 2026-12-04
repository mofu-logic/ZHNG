"""配当・優待マスタ画面（/master）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.formatting import fnum
from app.templating import templates

router = APIRouter()


@router.get("/master", response_class=HTMLResponse)
def master(request: Request):
    # 絞り込みはクライアント側の即時絞り込み（#252、保有株一覧と
    # 統一）。サーバは常に全行を返し、絞り込みの判定に必要な
    # 保有有無（held）も行に付けて返す。
    with db() as conn:
        rows = conn.execute(
            "SELECT d.code, d.dividend_forecast, d.dividend_auto,"
            " d.created_on, s.name, b.benefit_value, b.benefit_desc,"
            " b.benefit_status,"
            " EXISTS (SELECT 1 FROM holdings h WHERE h.code = d.code)"
            " AS held"
            " FROM dividend_benefits d"
            " LEFT JOIN stocks s ON s.code = d.code"
            " LEFT JOIN benefits b ON b.code = d.code"
            " ORDER BY d.code"
        ).fetchall()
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
        dict(rows=rows, editor=editor),
    )
