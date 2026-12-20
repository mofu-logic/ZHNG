"""株式イベント系ルート（/api/v1 の stock-events）。

保有系ルート（routes/holdings.py）から株式イベント API を
切り出したモジュール（#199 第2次分割）。振る舞い不変の移動
のみで、パス・メソッド・応答は holdings.py にあったときと
変えない。自身の APIRouter を持ち、main.py が取り込む。
保有系とは共有ヘルパーを持たず（使うのは DB・イベント記録・
行シリアライザ・銘柄名解決といった共通基盤だけ）、循環
import は生じない。
"""
from fastapi import APIRouter, HTTPException

from app.db import db
from app.fetch_store import save_resolved_snapshot
from app.formatting import fnum
from app.observability import emit_event
from app.routes.serializers import _date_out
from app.routes.trades import _resolve_trade_name
from app.schemas import StockEventIn
from app.services import (
    LinkageError,
    create_code_change_stock_event,
    create_other_acquisition_stock_event,
    create_stock_event,
    create_transfer_stock_event,
    delete_stock_event,
    preview_delete_stock_event,
    upsert_stock_info,
)

router = APIRouter()


def _create_transfer_event(payload: StockEventIn):
    if payload.from_account_type is None \
            or payload.to_account_type is None \
            or payload.shares is None:
        raise HTTPException(
            status_code=422,
            detail="移管元・移管先の口座と株数が必要です")
    try:
        with db() as conn:
            result = create_transfer_stock_event(
                conn, code=payload.code,
                from_account_type=payload.from_account_type,
                from_broker=payload.from_broker,
                to_account_type=payload.to_account_type,
                to_broker=payload.to_broker,
                shares=payload.shares,
                event_date=payload.event_date,
                source_type=payload.kind)
            conn.commit()
    except LinkageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    emit_event("stock_event.created", id=result["id"],
               code=result["code"], kind=result["kind"])
    return dict(
        id=result["id"], code=result["code"], kind=result["kind"],
        source_type=result["source_type"],
        event_group_id=result["event_group_id"],
        event_date=_date_out(result["event_date"]),
        used_price=fnum(result["used_price"]),
        used_price_date=_date_out(result["used_price_date"]),
    )


def _create_code_change_event(payload: StockEventIn):
    # A code change is per stock, not per key (Issue #257): no
    # account / broker is required, and any sent are ignored, as
    # with fields irrelevant to the other kinds.
    if payload.new_code is None or payload.allocated_shares is None:
        raise HTTPException(
            status_code=422,
            detail="新しい銘柄コード・割り当てられた株数"
                   "（全口座・全証券会社の合計）が必要です")
    # The new code's name resolves like a trade's (existing master
    # first, then resolve_stock_info; a failure aborts with 502).
    name, fetched = _resolve_trade_name(payload.new_code, None)
    try:
        with db() as conn:
            if fetched is not None:
                upsert_stock_info(
                    conn, payload.new_code, fetched[0], fetched[1],
                    fetched[2])
                save_resolved_snapshot(
                    conn, payload.new_code, fetched[3])
            result = create_code_change_stock_event(
                conn, code=payload.code, new_code=payload.new_code,
                event_date=payload.event_date,
                allocated_shares=payload.allocated_shares)
            conn.commit()
    except LinkageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    emit_event("stock_event.created", id=result["id"],
               code=result["code"], kind=result["kind"])
    return dict(
        id=result["id"], code=result["code"], kind=result["kind"],
        source_type=result["source_type"],
        event_group_id=result["event_group_id"],
        event_date=_date_out(result["event_date"]),
        new_code=payload.new_code, name=name,
    )


def _create_other_acquisition_event(payload: StockEventIn):
    if payload.account_type is None or payload.shares is None \
            or payload.price is None:
        raise HTTPException(
            status_code=422,
            detail="口座・株数・引き継いだ単価が必要です")
    try:
        with db() as conn:
            row = create_other_acquisition_stock_event(
                conn, code=payload.code,
                account_type=payload.account_type,
                broker=payload.broker, shares=payload.shares,
                price=payload.price, event_date=payload.event_date)
            conn.commit()
    except LinkageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    emit_event("stock_event.created", id=row["id"], code=row["code"],
               kind=row["kind"])
    return dict(
        id=row["id"], code=row["code"],
        account_type=row["account_type"], broker=row["broker"],
        kind=row["kind"], event_date=_date_out(row["event_date"]),
        shares=row["delta_shares"], price=fnum(row["price"]),
    )


def _create_ratio_event(payload: StockEventIn):
    # 133a accepts ratio events (split / consolidation).
    if payload.kind != "ratio" or payload.ratio_from is None \
            or payload.ratio_to is None or payload.account_type is None:
        raise HTTPException(
            status_code=422,
            detail="種別は分割・併合（ratio）のみで、比率が必要です")
    try:
        with db() as conn:
            row = create_stock_event(
                conn, code=payload.code,
                account_type=payload.account_type, broker=payload.broker,
                event_date=payload.event_date,
                ratio_from=payload.ratio_from, ratio_to=payload.ratio_to,
                fraction_price=payload.fraction_price)
            conn.commit()
    except LinkageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    emit_event("stock_event.created", id=row["id"], code=row["code"],
               kind=row["kind"])
    return dict(
        id=row["id"], code=row["code"], account_type=row["account_type"],
        broker=row["broker"], kind=row["kind"],
        event_date=_date_out(row["event_date"]),
        ratio=fnum(row["ratio"]), price=fnum(row["price"]),
    )


@router.post("/api/v1/stock-events", status_code=201, tags=["stock-events"])
def api_stock_events_create(payload: StockEventIn):
    if payload.kind in ("transfer", "reprice"):
        return _create_transfer_event(payload)
    if payload.kind == "code_change":
        return _create_code_change_event(payload)
    if payload.kind == "other_acquisition":
        return _create_other_acquisition_event(payload)
    return _create_ratio_event(payload)

@router.post("/api/v1/stock-events/{event_id}/delete-preview",
          tags=["stock-events"])
def api_stock_events_delete_preview(event_id: int):
    with db() as conn:
        outcome, preview = preview_delete_stock_event(conn, event_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404,
                            detail="stock event not found")
    return preview

@router.delete("/api/v1/stock-events/{event_id}", status_code=204,
            tags=["stock-events"])
def api_stock_events_delete(event_id: int):
    with db() as conn:
        outcome = delete_stock_event(conn, event_id)
        if outcome == "ok":
            conn.commit()
    if outcome == "not_found":
        raise HTTPException(status_code=404,
                            detail="stock event not found")
    emit_event("stock_event.deleted", id=event_id)
    return None
