"""優待の事実のルート（/api/v1/dividend-benefits）。

配当・優待マスタ画面の削除（Issue #956）に伴い、一覧取得と
優待だけの銘柄を登録する入口（POST）は無くした。残すのは
保有・購入候補・銘柄詳細から優待を編集するための単体取得と
更新だけである。単体取得は共通View stock_list_view から引く。
更新は状態によらず、銘柄詳細に出る銘柄（stocks／候補／保有／
benefits のいずれかに居る）を受け付ける。
"""
from fastapi import APIRouter, HTTPException

from app.core.dividend_forecast import dividend_join_sql
from app.db import db
from app.observability import emit_event
from app.routes.serializers import _benefit_out
from app.schemas import BenefitIn, BenefitOut
from app.services import update_benefit


# 優待1行の取得（優待項目は benefits 側が正で、共通View経由）。
# 配当予想は最新開示の配当予想（core.dividend_forecast の入口）
# から LATERAL＋OFFSET 0 で引く。
_BENEFIT_ROW_SELECT = (
    "SELECT v.code, div.dividend_forecast,"
    " div.dividend_disc_date,"
    " v.benefit_updated_on, v.name, v.benefit_value, v.benefit_desc,"
    " v.benefit_status, v.benefit_record_months,"
    " v.benefit_official_url"
    " FROM stock_list_view v"
    + dividend_join_sql("v.code")
)


def make_router():
    """優待の事実の router を作る。"""
    router = APIRouter()

    @router.get("/api/v1/dividend-benefits/{code}", response_model=BenefitOut, tags=["dividend-benefits"])
    def api_benefits_get(code: str):
        with db() as conn:
            row = conn.execute(
                _BENEFIT_ROW_SELECT + " WHERE v.code = %s",
                (code,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="dividend benefit not found")
        return _benefit_out(row)

    @router.put("/api/v1/dividend-benefits/{code}", response_model=BenefitOut, tags=["dividend-benefits"])
    def api_benefits_update(code: str, payload: BenefitIn):
        with db() as conn:
            try:
                updated = update_benefit(conn, code, **payload.model_dump(exclude_unset=True))
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e))
            if not updated:
                raise HTTPException(
                    status_code=404, detail="dividend benefit not found"
                )
            conn.commit()
            # 空更新で benefits 行が無い銘柄（銘柄だけ存在）でも
            # 保存値を返せるよう、コードを起点に左結合で引く。
            row = conn.execute(
                "SELECT base.code, div.dividend_forecast,"
                " div.dividend_disc_date, b.benefit_updated_on,"
                " s.name, b.benefit_value, b.benefit_desc,"
                " b.benefit_status, b.benefit_record_months,"
                " b.benefit_official_url"
                " FROM (SELECT %s AS code) base"
                " LEFT JOIN stocks s ON s.code = base.code"
                " LEFT JOIN benefits b ON b.code = base.code"
                + dividend_join_sql("base.code"),
                (code,),
            ).fetchone()
        emit_event("benefit.updated", code=code)
        return _benefit_out(row)

    return router
