"""優待メモ画面（/benefit-memos）と行フラグメント（/benefit-memos/rows）。"""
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


def _load_rows(conn, sort_key=None, sort_dir=None):
    return [_benefit_memo_out(r)
            for r in list_benefit_memo_rows(conn, sort_key, sort_dir)]


@router.get("/benefit-memos", response_class=HTMLResponse)
def benefit_memos_page(request: Request):
    with db() as conn:
        rows = _load_rows(conn)
        deadline_alerts = benefit_deadline_alerts(
            conn, app_config(conn)["benefit_deadline_alert_days"]
        )
    editor = {
        r["code"]: {field: r[field] for field in BENEFIT_MEMO_FIELDS}
        for r in rows
    }
    return templates.TemplateResponse(
        request, "benefit_memos.html",
        dict(rows=rows, editor=editor, deadline_alerts=deadline_alerts),
    )


@router.get("/benefit-memos/rows", response_class=HTMLResponse)
def benefit_memos_rows(request: Request):
    """ソート条件でサーバ側（DB）を並べ替えた行フラグメント。

    Issue #262 単位G: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。優待メモにはフィルタは無いため、受け取る条件は
    ソート（sort / dir）だけとする。
    """
    qp = request.query_params
    with db() as conn:
        rows = _load_rows(conn, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "benefit_memos_rows.html", dict(rows=rows),
    )
