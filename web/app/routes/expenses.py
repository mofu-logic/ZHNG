"""費用項目のルート（/api/v1/expense-items、Issue #117）。

書き込みは画面もこのAPIを通す（画面専用のPOSTは作らない）。
金額そのものはログに残さず、項目名と分類だけを記録する。
"""
from fastapi import APIRouter, HTTPException

from app.core.expenses import (
    ExpenseItemNotFound,
    ExpenseValidationError,
    create_item,
    delete_item,
    expense_view,
    update_item,
)
from app.db import db
from app.observability import emit_event
from app.schemas import (
    ExpenseItemCreateIn,
    ExpenseItemOut,
    ExpenseItemUpdateIn,
    ExpenseMutationOut,
    ExpenseViewOut,
)

router = APIRouter()


def _raise_not_found():
    raise HTTPException(
        status_code=404,
        detail="費用項目が登録されていません。画面を再読み込みしてください",
    )


@router.get("/api/v1/expense-items", response_model=ExpenseViewOut,
            tags=["expenses"])
def api_expense_items_list():
    with db() as conn:
        return expense_view(conn)


@router.post("/api/v1/expense-items", status_code=201,
             response_model=ExpenseItemOut, tags=["expenses"])
def api_expense_items_create(payload: ExpenseItemCreateIn):
    with db() as conn:
        item = create_item(conn, payload.category)
    emit_event("expense_item.created", category=item["category"],
               name=item["name"])
    return item


@router.put("/api/v1/expense-items/{item_id}",
            response_model=ExpenseMutationOut, tags=["expenses"])
def api_expense_items_update(item_id: int, payload: ExpenseItemUpdateIn):
    with db() as conn:
        try:
            item = update_item(
                conn, item_id, name=payload.name,
                amount_yen=payload.amount_yen, period=payload.period,
                item_type=payload.item_type, years=payload.years,
            )
        except ExpenseItemNotFound:
            _raise_not_found()
        except ExpenseValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        view = expense_view(conn)
    emit_event("expense_item.updated", category=item["category"],
               name=item["name"])
    return {**view, "item": item}


@router.delete("/api/v1/expense-items/{item_id}", status_code=204,
               tags=["expenses"])
def api_expense_items_delete(item_id: int):
    with db() as conn:
        try:
            item = delete_item(conn, item_id)
        except ExpenseItemNotFound:
            _raise_not_found()
    emit_event("expense_item.deleted", category=item["category"],
               name=item["name"])
    return None
