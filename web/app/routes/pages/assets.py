"""資産と収入画面（/assets、Issue #117・#846）。"""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.core.assets import asset_view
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


@router.get("/assets", response_class=HTMLResponse)
def assets_page(request: Request):
    with db() as conn:
        context = _categories_context(conn, None)
        context["saved_states"] = list_saved_states(conn)
    return templates.TemplateResponse(request, "assets.html", context)


@router.get("/assets/categories", response_class=HTMLResponse)
def assets_categories(request: Request,
                      saved_state_id: int | None = None):
    """分類節だけの部分描画（表示する資産の切り替え用、#846）。"""
    with db() as conn:
        context = _categories_context(conn, saved_state_id)
    return templates.TemplateResponse(
        request, "assets_categories.html", context)
