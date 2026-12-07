"""優待メモ画面（/benefit-memos）と行フラグメント（/benefit-memos/rows）。"""
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import JST
from app.db import db
from app.routes.serializers import _benefit_memo_out, _date_out
from app.services import (
    BENEFIT_MEMO_FIELDS,
    benefit_deadline_alerts,
    benefit_memo_display_dates,
    list_benefit_memo_rows,
)
from app.settings import app_config
from app.templating import templates

router = APIRouter()


def _load_rows(conn, sort_key=None, sort_dir=None, waiting=False,
               alert_days=0):
    """表示用に、表示する回の日付と期限の注意タグ要否を付けた行。

    データ（API が返す2回分）は変えず、表に出す値だけを表示する
    回のものとして付ける。期限の注意タグは、表示中の回の期限が
    設定日数以内（期限切れを含む）ときに付ける。
    """
    today = datetime.now(JST).date()
    rows = []
    for r in list_benefit_memo_rows(conn, sort_key, sort_dir, waiting):
        out = _benefit_memo_out(r)
        display = benefit_memo_display_dates(r, today)
        out["display_deadline"] = _date_out(display["deadline"])
        out["display_form_arrival"] = _date_out(display["form_arrival"])
        out["display_item_arrival"] = _date_out(display["item_arrival"])
        deadline = display["deadline"]
        out["deadline_alert"] = (
            deadline is not None
            and (deadline - today).days <= alert_days
        )
        rows.append(out)
    return rows


@router.get("/benefit-memos", response_class=HTMLResponse)
def benefit_memos_page(request: Request):
    with db() as conn:
        alert_days = app_config(conn)["benefit_deadline_alert_days"]
        rows = _load_rows(conn, alert_days=alert_days)
        deadline_alerts = benefit_deadline_alerts(conn, alert_days)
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
    """条件でサーバ側で絞り込み・並べ替えた行フラグメント。

    Issue #262 単位G: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。条件はソート（sort / dir）とフィルタ
    「配達待ちのみ」（waiting=1）。
    """
    qp = request.query_params
    with db() as conn:
        alert_days = app_config(conn)["benefit_deadline_alert_days"]
        rows = _load_rows(
            conn, qp.get("sort") or "", qp.get("dir") or "",
            waiting=qp.get("waiting") == "1", alert_days=alert_days,
        )
    return templates.TemplateResponse(
        request, "benefit_memos_rows.html", dict(rows=rows),
    )
