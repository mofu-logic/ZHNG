"""年間収入項目と保存済み年間収入のルート（/api/v1、Issue #1008）。

書き込みは画面もこのAPIを通す（画面専用のPOSTは作らない）。
金額そのものはログに残さず、項目名だけを記録する。
"""
from fastapi import APIRouter, HTTPException

from app.core.incomes import (
    IncomeItemNotFound,
    IncomeItemProtectedError,
    IncomeValidationError,
    create_item,
    delete_item,
    forecast_values,
    import_forecast,
    income_view,
    update_item,
)
from app.core.saved_income_states import (
    SavedIncomeStateDuplicateError,
    SavedIncomeStateNotFound,
    create_saved_state,
    delete_saved_state,
    list_saved_states,
    overwrite_saved_state,
    saved_state_view,
)
from app.db import db
from app.observability import emit_event
from app.schemas import (
    IncomeForecastValuesOut,
    IncomeItemOut,
    IncomeItemUpdateIn,
    IncomeMutationOut,
    IncomeViewOut,
    SavedIncomeStateCreateIn,
    SavedIncomeStateOut,
    SavedIncomeStateOverwriteIn,
    SavedIncomeStateViewOut,
)

router = APIRouter()


def _raise_not_found():
    raise HTTPException(
        status_code=404,
        detail="年間収入項目が登録されていません。"
               "画面を再読み込みしてください",
    )


@router.get("/api/v1/income-items", response_model=IncomeViewOut,
            tags=["incomes"])
def api_income_items_list():
    with db() as conn:
        return income_view(conn)


@router.post("/api/v1/income-items", status_code=201,
             response_model=IncomeItemOut, tags=["incomes"])
def api_income_items_create():
    with db() as conn:
        item = create_item(conn)
    emit_event("income_item.created")
    return item


@router.get("/api/v1/income-items/forecast-values",
            response_model=IncomeForecastValuesOut, tags=["incomes"])
def api_income_items_forecast_values():
    with db() as conn:
        return forecast_values(conn)


@router.post("/api/v1/income-items/import-dividend",
             response_model=IncomeMutationOut, tags=["incomes"])
def api_income_items_import_dividend():
    with db() as conn:
        item = import_forecast(conn, "dividend")
        view = income_view(conn)
    emit_event("income_item.dividend_imported", name=item["name"])
    return {**view, "item": item}


@router.post("/api/v1/income-items/import-distribution",
             response_model=IncomeMutationOut, tags=["incomes"])
def api_income_items_import_distribution():
    with db() as conn:
        item = import_forecast(conn, "distribution")
        view = income_view(conn)
    emit_event("income_item.distribution_imported",
               name=item["name"])
    return {**view, "item": item}


@router.put("/api/v1/income-items/{item_id}",
            response_model=IncomeMutationOut, tags=["incomes"])
def api_income_items_update(item_id: int,
                            payload: IncomeItemUpdateIn):
    with db() as conn:
        try:
            item = update_item(
                conn, item_id, name=payload.name,
                amount_yen=payload.amount_yen,
                period=payload.period,
                item_type=payload.item_type, years=payload.years,
            )
        except IncomeItemNotFound:
            _raise_not_found()
        except IncomeValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        view = income_view(conn)
    emit_event("income_item.updated", name=item["name"])
    return {**view, "item": item}


@router.delete("/api/v1/income-items/{item_id}", status_code=204,
               tags=["incomes"])
def api_income_items_delete(item_id: int):
    with db() as conn:
        try:
            item = delete_item(conn, item_id)
        except IncomeItemNotFound:
            _raise_not_found()
        except IncomeItemProtectedError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
    emit_event("income_item.deleted", name=item["name"])
    return None


def _raise_saved_not_found():
    raise HTTPException(
        status_code=404,
        detail="保存した年間収入が登録されていません。"
               "画面を再読み込みしてください",
    )


@router.get("/api/v1/saved-income-states",
            response_model=list[SavedIncomeStateOut], tags=["incomes"])
def api_saved_income_states_list():
    with db() as conn:
        return list_saved_states(conn)


@router.post("/api/v1/saved-income-states", status_code=201,
             response_model=SavedIncomeStateViewOut, tags=["incomes"])
def api_saved_income_states_create(
        payload: SavedIncomeStateCreateIn):
    items = [item.model_dump() for item in payload.items]
    with db() as conn:
        try:
            view = create_saved_state(conn, payload.name, items)
        except SavedIncomeStateDuplicateError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except IncomeValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    emit_event("saved_income_state.created", name=view["name"])
    return view


@router.get("/api/v1/saved-income-states/{state_id}",
            response_model=SavedIncomeStateViewOut, tags=["incomes"])
def api_saved_income_states_get(state_id: int):
    with db() as conn:
        try:
            return saved_state_view(conn, state_id)
        except SavedIncomeStateNotFound:
            _raise_saved_not_found()


@router.put("/api/v1/saved-income-states/{state_id}",
            response_model=SavedIncomeStateViewOut, tags=["incomes"])
def api_saved_income_states_overwrite(
        state_id: int, payload: SavedIncomeStateOverwriteIn):
    items = [item.model_dump() for item in payload.items]
    with db() as conn:
        try:
            view = overwrite_saved_state(conn, state_id, items)
        except SavedIncomeStateNotFound:
            _raise_saved_not_found()
        except IncomeValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    emit_event("saved_income_state.overwritten", name=view["name"])
    return view


@router.delete("/api/v1/saved-income-states/{state_id}",
               status_code=204, tags=["incomes"])
def api_saved_income_states_delete(state_id: int):
    with db() as conn:
        try:
            state = delete_saved_state(conn, state_id)
        except SavedIncomeStateNotFound:
            _raise_saved_not_found()
    emit_event("saved_income_state.deleted", name=state["name"])
    return None
