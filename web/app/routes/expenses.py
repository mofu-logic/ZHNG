"""費用項目と保存済み費用のルート（/api/v1、Issue #117・#856）。

書き込みは画面もこのAPIを通す（画面専用のPOSTは作らない）。
金額そのものはログに残さず、項目名と分類だけを記録する。
"""
from fastapi import APIRouter, HTTPException, Query

from app.core.expenses import (
    ExpenseItemNotFound,
    ExpenseValidationError,
    create_item,
    delete_item,
    expense_view,
    update_item,
)
from app.core.saved_expense_states import (
    SavedExpenseStateDuplicateError,
    SavedExpenseStateNotFound,
    create_saved_state,
    delete_saved_state,
    list_saved_states,
    overwrite_saved_state,
    saved_state_view,
)
from app.db import db
from app.observability import emit_event
from app.schemas import (
    ExpenseItemCreateIn,
    ExpenseItemOut,
    ExpenseItemUpdateIn,
    ExpenseMutationOut,
    ExpenseViewOut,
    SavedExpenseStateCreateIn,
    SavedExpenseStateOut,
    SavedExpenseStateOverwriteIn,
    SavedExpenseStateViewOut,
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


def _raise_saved_not_found():
    raise HTTPException(
        status_code=404,
        detail="保存した費用が登録されていません。"
               "画面を再読み込みしてください",
    )


@router.get("/api/v1/saved-expense-states",
            response_model=list[SavedExpenseStateOut], tags=["expenses"])
def api_saved_expense_states_list(
        category: str | None = Query(
            default=None,
            pattern=r"^(living_expenses|housing_individual"
                    r"|tax_social_insurance)$")):
    with db() as conn:
        return list_saved_states(conn, category)


@router.post("/api/v1/saved-expense-states", status_code=201,
             response_model=SavedExpenseStateViewOut, tags=["expenses"])
def api_saved_expense_states_create(payload: SavedExpenseStateCreateIn):
    items = [item.model_dump() for item in payload.items]
    with db() as conn:
        try:
            view = create_saved_state(
                conn, payload.category, payload.name, items)
        except SavedExpenseStateDuplicateError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except ExpenseValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    emit_event("saved_expense_state.created",
               category=view["category"], name=view["name"])
    return view


@router.get("/api/v1/saved-expense-states/{state_id}",
            response_model=SavedExpenseStateViewOut, tags=["expenses"])
def api_saved_expense_states_get(state_id: int):
    with db() as conn:
        try:
            return saved_state_view(conn, state_id)
        except SavedExpenseStateNotFound:
            _raise_saved_not_found()


@router.put("/api/v1/saved-expense-states/{state_id}",
            response_model=SavedExpenseStateViewOut, tags=["expenses"])
def api_saved_expense_states_overwrite(
        state_id: int, payload: SavedExpenseStateOverwriteIn):
    items = [item.model_dump() for item in payload.items]
    with db() as conn:
        try:
            view = overwrite_saved_state(conn, state_id, items)
        except SavedExpenseStateNotFound:
            _raise_saved_not_found()
        except ExpenseValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    emit_event("saved_expense_state.overwritten",
               category=view["category"], name=view["name"])
    return view


@router.delete("/api/v1/saved-expense-states/{state_id}",
               status_code=204, tags=["expenses"])
def api_saved_expense_states_delete(state_id: int):
    with db() as conn:
        try:
            state = delete_saved_state(conn, state_id)
        except SavedExpenseStateNotFound:
            _raise_saved_not_found()
    emit_event("saved_expense_state.deleted",
               category=state["category"], name=state["name"])
    return None
