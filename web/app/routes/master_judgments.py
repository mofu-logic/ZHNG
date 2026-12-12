"""銘柄判断のルート（/api/v1/stock-judgments）。

routes/master.py から切り出した（Issue #441）。
"""
from fastapi import APIRouter, HTTPException

from app.db import db
from app.observability import emit_event
from app.routes.serializers import _stock_judgment_out
from app.schemas import StockJudgmentIn, StockJudgmentOut
from app.services import get_stock_judgment, upsert_stock_judgment

router = APIRouter()


@router.put("/api/v1/stock-judgments/{code}", response_model=StockJudgmentOut, tags=["stock-judgments"])
def api_stock_judgments_update(code: str, payload: StockJudgmentIn):
    code = code.strip().upper()
    with db() as conn:
        updated = upsert_stock_judgment(
            conn, code, **payload.model_dump(exclude_unset=True)
        )
        if not updated:
            raise HTTPException(
                status_code=404, detail="銘柄が見つかりませんでした"
            )
        conn.commit()
        row = get_stock_judgment(conn, code)
    emit_event("stock_judgment.updated", code=code)
    return _stock_judgment_out(row)
