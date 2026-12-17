"""資産項目のルート（/api/v1/asset-items、Issue #117）。

書き込みは画面もこのAPIを通す（画面専用のPOSTは作らない）。
金額そのものはログに残さず、項目名と属性だけを記録する。
"""
from fastapi import APIRouter, HTTPException

from app.core.assets import (
    AssetItemNotFound,
    AssetItemProtectedError,
    AssetValidationError,
    asset_view,
    create_item,
    delete_item,
    import_stock_value,
    update_item,
)
from app.db import db
from app.observability import emit_event
from app.schemas import (
    AssetItemCreateIn,
    AssetItemOut,
    AssetItemUpdateIn,
    AssetMutationOut,
    AssetViewOut,
)

router = APIRouter()


def _raise_not_found():
    raise HTTPException(
        status_code=404,
        detail="資産項目が登録されていません。画面を再読み込みしてください",
    )


@router.get("/api/v1/asset-items", response_model=AssetViewOut,
            tags=["assets"])
def api_asset_items_list():
    with db() as conn:
        return asset_view(conn)


@router.post("/api/v1/asset-items", status_code=201,
             response_model=AssetItemOut, tags=["assets"])
def api_asset_items_create(payload: AssetItemCreateIn):
    with db() as conn:
        item = create_item(conn, payload.category)
    emit_event("asset_item.created", category=item["category"],
               name=item["name"])
    return item


@router.post("/api/v1/asset-items/import-stock-value",
             response_model=AssetMutationOut, tags=["assets"])
def api_asset_items_import_stock_value():
    with db() as conn:
        item = import_stock_value(conn)
        view = asset_view(conn)
    emit_event("asset_item.stock_value_imported", name=item["name"])
    return {**view, "item": item}


@router.put("/api/v1/asset-items/{item_id}",
            response_model=AssetMutationOut, tags=["assets"])
def api_asset_items_update(item_id: int, payload: AssetItemUpdateIn):
    with db() as conn:
        try:
            item = update_item(
                conn, item_id, name=payload.name,
                amount_yen=payload.amount_yen,
                monthly_contribution_yen=payload.monthly_contribution_yen,
            )
        except AssetItemNotFound:
            _raise_not_found()
        except AssetValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        view = asset_view(conn)
    emit_event("asset_item.updated", category=item["category"],
               name=item["name"])
    return {**view, "item": item}


@router.delete("/api/v1/asset-items/{item_id}", status_code=204,
               tags=["assets"])
def api_asset_items_delete(item_id: int):
    with db() as conn:
        try:
            item = delete_item(conn, item_id)
        except AssetItemNotFound:
            _raise_not_found()
        except AssetItemProtectedError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
    emit_event("asset_item.deleted", category=item["category"],
               name=item["name"])
    return None
