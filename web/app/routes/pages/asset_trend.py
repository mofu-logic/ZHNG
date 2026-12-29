"""資産推移グラフ画面（/asset-trend-graph、Issue #860）。

表示データは API（/api/v1/asset-trend-graph）から取り、組み合わせ
の変更でその場で描き直す。計算はサーバ側（core.asset_trend）に
1か所だけ置く。
"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.templating import templates

router = APIRouter()


@router.get("/asset-trend-graph", response_class=HTMLResponse)
def asset_trend_graph_page(request: Request):
    return templates.TemplateResponse(
        request, "asset_trend_graph.html", {})
