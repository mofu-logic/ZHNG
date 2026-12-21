"""配当・優待マスタのルート（/api/v1/dividend-benefits）。

routes/master.py から切り出した（Issue #441）。銘柄名の解決は
app.stock_resolve.resolve_stock_info を、呼び出し時点でモジュール
経由で引く（テストの差し替え接点は実体側、Issue #601）。

一覧は benefits から優待「あり」で絞って引く（Issue #614）。
単体取得・更新は状態によらず benefits 行があれば受け付ける
（銘柄詳細のその場編集、Issue #608）。削除操作は廃止した。
"""
import asyncio

from fastapi import APIRouter, HTTPException

from app import fetch_service, stock_resolve
from app.core.dividend_forecast import dividend_join_sql
from app.db import db
from app.observability import emit_event
from app.routes.serializers import _benefit_out
from app.schemas import BenefitCreateIn, BenefitIn, BenefitOut
from app.services import (
    apply_benefit_status_change,
    current_benefit_status,
    update_benefit,
    upsert_stock_info,
    validate_benefit_status_transition,
)


# 配当・優待マスタ1行の取得（優待項目は benefits 側が正）。
# 配当予想は最新開示の配当予想（core.dividend_forecast の入口）から
# 引く。マスタ自体は配当を持たない（Issue #577）。
_MASTER_ROW_SELECT = (
    "SELECT b.code, div.dividend_forecast,"
    " div.dividend_disc_date,"
    " b.created_on, s.name, b.benefit_value, b.benefit_desc,"
    " b.benefit_status, b.benefit_record_months,"
    " b.benefit_official_url"
    " FROM benefits b"
    " LEFT JOIN stocks s ON s.code = b.code"
    + dividend_join_sql("b.code")
)


def make_router():
    """配当・優待マスタの router を作る。"""
    router = APIRouter()

    @router.get("/api/v1/dividend-benefits", response_model=list[BenefitOut], tags=["dividend-benefits"])
    def api_benefits_list():
        with db() as conn:
            rows = conn.execute(
                _MASTER_ROW_SELECT
                + " WHERE b.benefit_status = 'あり' ORDER BY b.code"
            ).fetchall()
        return [_benefit_out(r) for r in rows]


    @router.get("/api/v1/dividend-benefits/{code}", response_model=BenefitOut, tags=["dividend-benefits"])
    def api_benefits_get(code: str):
        with db() as conn:
            row = conn.execute(
                _MASTER_ROW_SELECT + " WHERE b.code = %s",
                (code,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="dividend benefit not found")
        return _benefit_out(row)


    @router.post("/api/v1/dividend-benefits", status_code=201, response_model=BenefitOut, tags=["dividend-benefits"])
    def api_benefits_create(payload: BenefitCreateIn):
        code = payload.code.strip().upper()
        if payload.benefit_status is not None:
            # 起点は固定値ではなく、その銘柄の現在の状態（既存銘柄への
            # 追加でも禁止遷移を通さず、許可遷移を誤って拒否しない）。
            with db() as conn:
                current = current_benefit_status(conn, code)
            try:
                validate_benefit_status_transition(
                    current, payload.benefit_status)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e))
        # 銘柄名は既存の名称解決（resolve_stock_info）で引く。
        # 解決できないコードでは benefits 行も作らない
        # （候補登録と同じ）。
        try:
            market, name, price, fields = asyncio.run(
                stock_resolve.resolve_stock_info(code, allow_no_price=True))
        except RuntimeError as e:
            raise HTTPException(
                status_code=502, detail=f"銘柄情報を取得できませんでした: {e}"
            )
        if not name:
            name = code
        with db() as conn:
            upsert_stock_info(conn, code, name, market,
                              fields.get("業種"))
            # 解決済みの配当・指標を日次スナップショットへ保存し、
            # 登録直後の空欄と古い配当を解消する（Issue #577）。
            fetch_service.save_resolved_snapshot(conn, code, fields)
            conn.execute(
                "INSERT INTO benefits(code) VALUES (%s)"
                " ON CONFLICT(code) DO NOTHING",
                (code,),
            )
            apply_benefit_status_change(conn, code, payload.benefit_status)
            conn.commit()
            row = conn.execute(
                _MASTER_ROW_SELECT + " WHERE b.code = %s",
                (code,),
            ).fetchone()
        emit_event("benefit.added", code=code, name=name)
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
                " div.dividend_disc_date, b.created_on,"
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
