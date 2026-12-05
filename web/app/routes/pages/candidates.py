"""購入候補画面（/candidates）と行フラグメント（/candidates/rows）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.routes.serializers import _candidate_out
from app.services import list_candidate_rows
from app.settings import app_config
from app.templating import templates

router = APIRouter()


def _load_rows(conn, sort_key=None, sort_dir=None):
    return [_candidate_out(r)
            for r in list_candidate_rows(conn, sort_key, sort_dir)]


@router.get("/candidates", response_class=HTMLResponse)
def candidates_page(request: Request):
    with db() as conn:
        rows = _load_rows(conn)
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


@router.get("/candidates/rows", response_class=HTMLResponse)
def candidates_rows(request: Request):
    """ソート条件でサーバ側（DB）を並べ替えた行フラグメント。

    Issue #262 単位F: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。購入候補にはフィルタは無いため、受け取る条件は
    ソート（sort / dir）だけとする。
    """
    qp = request.query_params
    with db() as conn:
        rows = _load_rows(conn, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "candidates_rows.html", dict(rows=rows),
    )
