"""費用と税金画面（/expenses、Issue #117・#856）。"""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.core.expenses import CATEGORIES, ITEM_TYPES, expense_view
from app.core.saved_expense_states import (
    SavedExpenseStateNotFound,
    list_saved_states,
    saved_state_view,
)
from app.db import db
from app.templating import templates

router = APIRouter()


@router.get("/expenses", response_class=HTMLResponse)
def expenses_page(request: Request):
    with db() as conn:
        view = expense_view(conn)
        saved = list_saved_states(conn)
    for cat in view["categories"]:
        cat["saved_states"] = [
            s for s in saved if s["category"] == cat["key"]]
    return templates.TemplateResponse(request, "expenses.html", view)


@router.get("/expenses/category", response_class=HTMLResponse)
def expenses_category(request: Request, category: str,
                      saved_state_id: int | None = None):
    """1分類分の部分描画（表示する費用の切り替え用、#856）。"""
    cat_def = next((c for c in CATEGORIES if c["key"] == category),
                   None)
    if cat_def is None:
        raise HTTPException(
            status_code=404,
            detail="費用の分類が登録されていません。"
                   "画面を再読み込みしてください")
    with db() as conn:
        if saved_state_id is None:
            view = expense_view(conn)
            cat = next(c for c in view["categories"]
                       if c["key"] == category)
        else:
            try:
                state = saved_state_view(conn, saved_state_id)
            except SavedExpenseStateNotFound as e:
                raise HTTPException(
                    status_code=404,
                    detail="保存した費用が登録されていません。"
                           "画面を再読み込みしてください") from e
            if state["category"] != category:
                raise HTTPException(
                    status_code=404,
                    detail="保存した費用が登録されていません。"
                           "画面を再読み込みしてください")
            cat = {**cat_def, "items": state["items"],
                   "subtotal_annual_yen": state["subtotal_annual_yen"],
                   "once_total_yen": state["once_total_yen"]}
    return templates.TemplateResponse(
        request, "expenses_category_body.html",
        {"cat": cat, "item_types": ITEM_TYPES})
