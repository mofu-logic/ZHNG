"""資産と収入画面（/assets、Issue #117・#846・#1008）。"""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.config import INDUSTRY_PALETTE
from app.core.assets import asset_view
from app.core.incomes import ITEM_TYPES, income_view
from app.core.saved_income_states import (
    SavedIncomeStateNotFound,
)
from app.core.saved_income_states import (
    list_saved_states as list_saved_income_states,
)
from app.core.saved_income_states import (
    saved_state_view as saved_income_state_view,
)
from app.core.saved_asset_states import (
    CURRENT_ASSET_NAME,
    SavedAssetStateNotFound,
    list_saved_states,
    saved_state_view,
)
from app.db import db
from app.templating import templates

router = APIRouter()


def _categories_context(conn, saved_state_id):
    """分類節の描画に必要な表示と、表示中状態の名前を返す。"""
    if saved_state_id is None:
        view = asset_view(conn)
        return {**view, "state_name": CURRENT_ASSET_NAME,
                "current_total_yen": view["total_yen"]}
    try:
        view = saved_state_view(conn, saved_state_id)
    except SavedAssetStateNotFound as e:
        raise HTTPException(
            status_code=404,
            detail="保存した資産が登録されていません。"
                   "画面を再読み込みしてください",
        ) from e
    return {**view, "state_name": view["name"]}


def _income_context(conn, saved_state_id):
    """年間収入の節の描画に必要な表示を返す（Issue #1008）。"""
    if saved_state_id is None:
        income = income_view(conn)
    else:
        try:
            income = saved_income_state_view(conn, saved_state_id)
        except SavedIncomeStateNotFound as e:
            raise HTTPException(
                status_code=404,
                detail="保存した年間収入が登録されていません。"
                       "画面を再読み込みしてください",
            ) from e
    return {"income": income, "item_types": ITEM_TYPES,
            # chart-palette の3番目（青）。画面側で独自の色を
            # 持たず、パレットの定義から選ぶ。
            "income_chart_color": INDUSTRY_PALETTE[2]}


@router.get("/assets", response_class=HTMLResponse)
def assets_page(request: Request):
    with db() as conn:
        context = _categories_context(conn, None)
        context["saved_states"] = list_saved_states(conn)
        context.update(_income_context(conn, None))
        context["saved_income_states"] = list_saved_income_states(conn)
    return templates.TemplateResponse(request, "assets.html", context)


@router.get("/assets/income", response_class=HTMLResponse)
def assets_income(request: Request,
                  saved_state_id: int | None = None):
    """年間収入の表だけの部分描画（表示の切り替え用、#1008）。"""
    with db() as conn:
        context = _income_context(conn, saved_state_id)
    return templates.TemplateResponse(
        request, "income_body.html", context)


@router.get("/assets/categories", response_class=HTMLResponse)
def assets_categories(request: Request,
                      saved_state_id: int | None = None):
    """分類節だけの部分描画（表示する資産の切り替え用、#846）。"""
    with db() as conn:
        context = _categories_context(conn, saved_state_id)
    return templates.TemplateResponse(
        request, "assets_categories.html", context)
