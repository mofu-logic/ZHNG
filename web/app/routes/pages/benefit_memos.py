"""優待メモ画面（/benefit-memos）と行フラグメント（/benefit-memos/rows）。"""
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import JST
from app.db import db
from app.routes.pages.common import initial_filter, saved_sort
from app.routes.serializers import _benefit_memo_out
from app.services import (
    BENEFIT_MEMO_FIELDS,
    benefit_deadline_alerts,
    list_benefit_memo_rows,
)
from app.settings import app_config
from app.templating import templates

router = APIRouter()


def _load_rows(conn, sort_key=None, sort_dir=None, waiting=False,
               alert_days=0):
    """表示対象の行をシリアライズし、申込期限の注意タグ要否を付けたもの。

    申込期限が設定日数以内（期限切れを含む）の行は、期限セルの
    値に注意色タグを付ける（従来の見え方）。
    """
    today = datetime.now(JST).date()
    rows = []
    for r in list_benefit_memo_rows(conn, sort_key, sort_dir, waiting):
        out = _benefit_memo_out(r)
        deadline = r["application_deadline"]
        out["deadline_alert"] = (
            deadline is not None
            and (deadline - today).days <= alert_days
        )
        rows.append(out)
    return rows


@router.get("/benefit-memos", response_class=HTMLResponse)
def benefit_memos_page(request: Request):
    # 保存済みフィルタ「配達待ちのみ」（#910）。URL明示指定が
    # 保存値より優先し、waiting=1 以外は絞り込みなし。
    qp = initial_filter(request, "benefit-memos", ("waiting",))
    waiting = qp.get("waiting") == "1"
    with db() as conn:
        alert_days = app_config(conn)["benefit_deadline_alert_days"]
        # 編集ダイアログの初期値は全件分が要る（クリア後に
        # 現れる行も編集できるよう、editor は絞り込み前から作る）。
        all_rows = _load_rows(conn, *saved_sort(request, "benefit-memos"),
                              alert_days=alert_days)
        rows = (_load_rows(conn, *saved_sort(request, "benefit-memos"),
                           waiting=True, alert_days=alert_days)
                if waiting else all_rows)
        deadline_alerts = benefit_deadline_alerts(conn, alert_days)
    editor = {
        r["code"]: {field: r[field] for field in BENEFIT_MEMO_FIELDS}
        for r in all_rows
    }
    return templates.TemplateResponse(
        request, "benefit_memos.html",
        dict(rows=rows, editor=editor, deadline_alerts=deadline_alerts,
             waiting_filter=waiting),
    )


@router.get("/benefit-memos/rows", response_class=HTMLResponse)
def benefit_memos_rows(request: Request):
    """条件でサーバ側で絞り込み・並べ替えた行フラグメント。

    Issue #262 単位G: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。条件はソート（sort / dir）とフィルタ
    「配達待ちのみ」（waiting=1。申込状態が「配達待ち」の行）。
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
