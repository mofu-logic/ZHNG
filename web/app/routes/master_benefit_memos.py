"""優待メモのルート（/api/v1/benefit-memos）。

routes/master.py から切り出した（Issue #441）。
"""
from fastapi import APIRouter, HTTPException

from app.db import db
from app.observability import emit_event
from app.routes.serializers import _benefit_memo_out
from app.schemas import BenefitMemoIn, BenefitMemoOut
from app.services import (
    get_benefit_memo_row,
    list_benefit_memo_rows,
    upsert_benefit_memo,
)

router = APIRouter()


@router.get("/api/v1/benefit-memos", response_model=list[BenefitMemoOut], tags=["benefit-memos"])
def api_benefit_memos_list():
    with db() as conn:
        rows = list_benefit_memo_rows(conn)
    return [_benefit_memo_out(r) for r in rows]


@router.put("/api/v1/benefit-memos/{code}", response_model=BenefitMemoOut, tags=["benefit-memos"])
def api_benefit_memos_update(code: str, payload: BenefitMemoIn):
    code = code.strip().upper()
    with db() as conn:
        updated = upsert_benefit_memo(
            conn, code, **payload.model_dump(exclude_unset=True)
        )
        if not updated:
            raise HTTPException(
                status_code=404, detail="銘柄が見つかりませんでした"
            )
        conn.commit()
        row = get_benefit_memo_row(conn, code)
    emit_event("benefit_memo.updated", code=code)
    return _benefit_memo_out(row)
