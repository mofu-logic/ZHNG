"""データ更新画面（/data）: 各種データ取得結果の表示（Issue #640）。

行の組み立ては app.core.data_results が担い、ここは画面ハンドラ
だけを持つ。手動取得の入口（旧 POST /fetch・/api/fetch-status・
/data/rows）は更新ボタン廃止に伴い削除した。
"""
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import JST
from app.core.data_results import data_result_groups
from app.db import db
from app.settings import app_config
from app.templating import templates

router = APIRouter()


@router.get("/data", response_class=HTMLResponse)
def data_page(request: Request):
    today = datetime.now(JST).date()
    with db() as conn:
        fetch_start_time = app_config(conn)["fetch_start_time"]
        groups = data_result_groups(conn, fetch_start_time, today)
    return templates.TemplateResponse(
        request, "data.html", dict(groups=groups),
    )
