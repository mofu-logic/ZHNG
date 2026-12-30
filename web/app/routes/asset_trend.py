"""資産推移グラフの組み合わせのルート（Issue #860）。

書き込みは画面もこのAPIを通す（画面専用のPOSTは作らない）。
金額そのものはログに残さず、組み合わせ名だけを記録する。
"""
from fastapi import APIRouter, HTTPException

from app.core.asset_trend_combinations import (
    CombinationConflictError,
    CombinationNotFound,
    CombinationValidationError,
    delete_combination,
    duplicate_combination,
    preview_combination,
    set_editing,
    set_visibility,
    trend_view,
    update_combination,
)
from app.db import db
from app.observability import emit_event
from app.schemas import (
    AssetTrendCombinationDraftIn,
    AssetTrendCombinationDuplicateIn,
    AssetTrendCombinationUpdateIn,
    AssetTrendEditingIn,
    AssetTrendVisibilityIn,
    AssetTrendViewOut,
)

router = APIRouter()


def _raise_not_found():
    raise HTTPException(
        status_code=404,
        detail="組み合わせが登録されていません。"
               "画面を再読み込みしてください",
    )


@router.get("/api/v1/asset-trend-graph",
            response_model=AssetTrendViewOut, tags=["asset-trend"])
def api_asset_trend_graph():
    with db() as conn:
        return trend_view(conn)


@router.put("/api/v1/asset-trend-graph/editing",
            response_model=AssetTrendViewOut, tags=["asset-trend"])
def api_asset_trend_editing(payload: AssetTrendEditingIn):
    with db() as conn:
        try:
            return set_editing(conn, payload.combination_id)
        except CombinationNotFound:
            _raise_not_found()


@router.post("/api/v1/asset-trend-graph/preview",
             response_model=AssetTrendViewOut, tags=["asset-trend"])
def api_asset_trend_preview(payload: AssetTrendCombinationDraftIn):
    """下書きの前提で表示を組み立てる（保存しない、#880）。"""
    with db() as conn:
        try:
            return preview_combination(conn, payload.model_dump())
        except CombinationNotFound:
            _raise_not_found()
        except CombinationValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e


@router.post("/api/v1/asset-trend-combinations", status_code=201,
             response_model=AssetTrendViewOut, tags=["asset-trend"])
def api_asset_trend_combinations_create(
        payload: AssetTrendCombinationDuplicateIn):
    with db() as conn:
        try:
            view = duplicate_combination(
                conn, payload.source_combination_id,
                name=payload.name,
                draft=(payload.draft.model_dump()
                       if payload.draft is not None else None))
        except CombinationNotFound:
            _raise_not_found()
        except CombinationValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        except CombinationConflictError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
    emit_event("asset_trend_combination.created")
    return view


@router.put("/api/v1/asset-trend-combinations/{combination_id}",
            response_model=AssetTrendViewOut, tags=["asset-trend"])
def api_asset_trend_combinations_update(
        combination_id: int,
        payload: AssetTrendCombinationUpdateIn):
    with db() as conn:
        try:
            view = update_combination(
                conn, combination_id, payload.model_dump())
        except CombinationNotFound:
            _raise_not_found()
        except CombinationValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    emit_event("asset_trend_combination.updated", name=payload.name)
    return view


@router.delete("/api/v1/asset-trend-combinations/{combination_id}",
               response_model=AssetTrendViewOut, tags=["asset-trend"])
def api_asset_trend_combinations_delete(combination_id: int):
    with db() as conn:
        try:
            view = delete_combination(conn, combination_id)
        except CombinationNotFound:
            _raise_not_found()
        except CombinationConflictError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
    emit_event("asset_trend_combination.deleted")
    return view


@router.put("/api/v1/asset-trend-combinations/{combination_id}"
            "/visibility",
            response_model=AssetTrendViewOut, tags=["asset-trend"])
def api_asset_trend_combinations_visibility(
        combination_id: int, payload: AssetTrendVisibilityIn):
    """表示フラグだけ即時保存する（下書き込み判定、#880）。"""
    with db() as conn:
        try:
            view = set_visibility(
                conn, combination_id, payload.is_visible,
                draft=(payload.draft.model_dump()
                       if payload.draft is not None else None))
        except CombinationNotFound:
            _raise_not_found()
        except CombinationValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    emit_event("asset_trend_combination.visibility_updated")
    return view
