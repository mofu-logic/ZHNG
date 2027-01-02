"""データ更新画面（/data）: AIでの優待情報取得・保有株のニュース取得と
各種データ取得結果。

行の組み立ては app.core.data_results、優待情報取得は
app.core.ai_benefit_fetch、保有株のニュース取得は
app.core.ai_ir_check が担い、ここは画面ハンドラだけを持つ。
手動取得の入口（旧 POST /fetch・/api/fetch-status・/data/rows）は
更新ボタン廃止に伴い削除した（Issue #640）。AIでの優待情報取得の
開始・進捗は /api/v1/ai-benefit-fetches（Issue #995）、保有株の
ニュース取得の開始・進捗は /api/v1/ir-checks（Issue #1035で
サマリーから移設。結果表示はサマリー）。
"""
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import JST
from app.core.ai_benefit_fetch import (
    benefit_fetch_connection_options,
    latest_benefit_fetch,
    target_count,
)
from app.core.ai_ir_check import (
    ir_check_connection_options,
    latest_ir_check,
)
from app.core.data_results import data_result_groups
from app.db import db
from app.fetch_scheduler import NIGHTLY_BATCH_START_TIME
from app.templating import templates

router = APIRouter()


@router.get("/data", response_class=HTMLResponse)
def data_page(request: Request):
    now = datetime.now(JST)
    with db() as conn:
        groups = data_result_groups(conn, now)
        benefit_fetch = latest_benefit_fetch(conn)
        benefit_connections = benefit_fetch_connection_options(conn)
        benefit_target_count = target_count(conn)
        ir_check = latest_ir_check(conn)
        ir_connections = ir_check_connection_options(conn)
    return templates.TemplateResponse(
        request, "data.html",
        dict(groups=groups,
             nightly_batch_start_time=NIGHTLY_BATCH_START_TIME,
             benefit_fetch=benefit_fetch,
             benefit_connections=benefit_connections,
             benefit_target_count=benefit_target_count,
             ir_check=ir_check,
             ir_connections=ir_connections),
    )
