"""売買系ルート（/api/v1 の buys / sales）。

main.py から分割した売買ハンドラと、売買だけが使うヘルパーを
APIRouter としてここに置く（#78 単位2b-1）。main.py 側の基盤系
には依存しない。訂正系の共通ヘルパー（_preview_correction /
_apply_correction_endpoint）と銘柄名解決（_resolve_trade_name）は
holdings 側の訂正系・銘柄イベントからも使うため、ここから
import される。
"""
import asyncio

from fastapi import APIRouter, HTTPException

from app.db import db
from app.observability import emit_event
from app.routes.serializers import _buy_out, _date_out, _sale_out
from app.schemas import (
    BuyIn,
    BuyOut,
    CorrectionIn,
    CorrectionPreviewOut,
    ExecutionIn,
    SaleIn,
    SaleOut,
    TradeDeletePreviewOut,
)
from app.services import (
    BaselineChoiceRequired,
    apply_benefit_status_always,
    ExecutionConflictError,
    LinkageError,
    add_buy_execution,
    add_sale_execution,
    apply_buy_correction,
    apply_sale_correction,
    buy_linkage_applies,
    cancel_buy,
    cancel_sale,
    create_buy,
    create_sale,
    delete_buy,
    delete_sale,
    preview_buy_correction,
    preview_delete_buy,
    preview_delete_sale,
    preview_sale_correction,
    upsert_stock_info,
)
from app.fetch_store import save_resolved_snapshot
from app import stock_resolve
from app.stock_resolve import stock_info_incomplete

router = APIRouter()


def _raise_baseline_choice(e):
    """Turn a service-layer baseline choice into the 409 response:
    the choice figures ride in detail (spec 3.5)."""
    choice = dict(e.choice)
    choice["baseline_date"] = _date_out(choice["baseline_date"])
    raise HTTPException(status_code=409, detail=choice)

@router.get("/api/v1/buys", response_model=list[BuyOut], tags=["buys"])
def api_buys_list():
    with db() as conn:
        rows = conn.execute(
            "SELECT buy_lots.*, COALESCE(stocks.name, buy_lots.name) AS name,"
            " j.policy AS policy"
            " FROM buy_lots"
            " LEFT JOIN stocks ON stocks.code = buy_lots.code"
            " LEFT JOIN stock_judgments j ON j.code = buy_lots.code"
            " ORDER BY buy_lots.executed_date DESC NULLS LAST, buy_lots.id DESC"
        ).fetchall()
    return [_buy_out(r) for r in rows]

def _fetch_stock_info(code):
    """Resolve (name, market, industry) for one code the same way
    purchase-candidate registration does (existing stocks, then the
    J-Quants master, then the quotation-derived master; #502).
    A code that cannot be resolved is a 502; the caller registers
    nothing then."""
    try:
        market, name, price, fields = asyncio.run(
            stock_resolve.resolve_stock_info(
                code, allow_no_price=True))
    except RuntimeError as e:
        raise HTTPException(
            status_code=502,
            detail=f"銘柄情報を取得できませんでした: {e}",
        )
    return (name or code), market, fields.get("業種"), fields

def _resolve_trade_name(code, supplied_name, *, fetch_unknown=False):
    # Resolve the name a buy or sale is recorded with.
    # Returns (name, fetched): fetched is the (name, market,
    # industry) tuple the caller must register in the stock
    # master, or None when nothing was fetched. An explicitly
    # supplied name wins as-is for the trade record. Without one,
    # the name in the stock master fills in. A code the master
    # does not know, or knows only incompletely (empty name /
    # market / industry), is resolved via resolve_stock_info so the
    # empty fields are filled the same way at every entrance
    # (#502); non-empty existing values win in resolution, and a
    # failure aborts the registration with a 502 so nothing is
    # stored. The one exception is a supplied name for a code the
    # master does not know at all: that resolves only when
    # fetch_unknown is set (a linked buy needs the master row,
    # market included, either way, because a row created from the
    # supplied name alone would have no market and fail every
    # nightly fetch); an unlinked trade with a supplied name keeps
    # the name without creating a master row, as before.
    with db() as conn:
        master = conn.execute(
            "SELECT name, market, industry FROM stocks"
            " WHERE code = %s", (code,)
        ).fetchone()
    if supplied_name is not None:
        if master is None:
            if fetch_unknown:
                return supplied_name, _fetch_stock_info(code)
            return supplied_name, None
        if stock_info_incomplete(master):
            return supplied_name, _fetch_stock_info(code)
        return supplied_name, None
    if not stock_info_incomplete(master):
        return master["name"], None
    fetched = _fetch_stock_info(code)
    return fetched[0], fetched

def _display_out(out_fn, row):
    """Serialize a trade row with the display name resolved the
    same way as the order lists: the stock master's current name
    (stocks.name) wins, the name recorded on the trade is the
    fallback when the master has no name for the code. Only the
    response is resolved; the stored buy_lots.name / sales.name
    values are never rewritten here. Used by the single-row
    responses whose name reaches the user as display text
    (cancel and execution addition, for buys and sales alike).
    Create responses are deliberately excluded: registration
    keeps the explicitly supplied name as-is (existing contract
    pinned by test_buy_explicit_name_wins_over_master)."""
    out = out_fn(row)
    with db() as conn:
        master = conn.execute(
            "SELECT name FROM stocks WHERE code = %s", (row["code"],)
        ).fetchone()
        if "policy" in out:
            # 方針は銘柄の現在の値（Issue #582）。
            judgment = conn.execute(
                "SELECT policy FROM stock_judgments WHERE code = %s",
                (row["code"],),
            ).fetchone()
            out["policy"] = judgment["policy"] if judgment else None
    if master is not None and master["name"]:
        out["name"] = master["name"]
    return out

@router.post("/api/v1/buys", status_code=201, response_model=BuyOut, tags=["buys"])
def api_buys_create(payload: BuyIn):
    # The server fills the name in when none was supplied (stock
    # master, or resolve_stock_info for an unknown code); a linked buy
    # resolves an
    # unknown code even when a name was supplied, so the master row
    # exists with its market. See _resolve_trade_name.
    name, fetched = _resolve_trade_name(
        payload.code, payload.name,
        fetch_unknown=buy_linkage_applies(
            account_type=payload.account_type, status=payload.status,
            shares=payload.shares, avg_price=payload.avg_price,
            executed_shares=payload.executed_shares,
        ),
    )
    try:
        with db() as conn:
            kwargs = payload.model_dump()
            kwargs["name"] = name
            benefit_status = kwargs.pop("benefit_status", None)
            if fetched is not None:
                upsert_stock_info(conn, payload.code, fetched[0],
                                  fetched[1], fetched[2])
                save_resolved_snapshot(conn, payload.code, fetched[3])
            row = create_buy(conn, **kwargs)
            # 優待は、送られた値を遷移制約なしに常時 benefits へ
            # 反映する（#252）。送られなければ何もしない。
            apply_benefit_status_always(conn, payload.code, benefit_status)
            conn.commit()
    except BaselineChoiceRequired as e:
        _raise_baseline_choice(e)
    except LinkageError as e:
        # Over-execution, a future executed date or an unregistered
        # broker: the buy itself is not registered either.
        raise HTTPException(status_code=422, detail=str(e))
    emit_event("history.buy_created", id=row["id"], code=row["code"],
               status=row["status"])
    return _buy_out(row)

def _raise_for_cancel_outcome(outcome, *, not_found_detail):
    """Map a cancel_buy/cancel_sale outcome to its HTTP error.

    Shared by the buy and sale cancel endpoints: every non-'ok'
    outcome raises, 'ok' returns without raising. Only the
    not-found detail differs between buys and sales."""
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail=not_found_detail)
    if outcome == "already":
        raise HTTPException(status_code=409, detail="すでに取り消されています")
    if outcome == "fully_executed":
        raise HTTPException(
            status_code=409,
            detail="完全約定した注文は取り消せません",
        )

@router.post("/api/v1/buys/{lot_id}/cancel", response_model=BuyOut, tags=["buys"])
def api_buys_cancel(lot_id: int):
    with db() as conn:
        outcome, row = cancel_buy(conn, lot_id)
        if outcome == "ok":
            conn.commit()
    _raise_for_cancel_outcome(outcome, not_found_detail="buy lot not found")
    emit_event("history.buy_cancelled", id=lot_id, code=row["code"])
    return _display_out(_buy_out, row)

def _add_execution(add_fn, trade_id, payload, *, not_found_detail,
                   event_name, out_fn):
    """Shared flow for buy/sale execution additions: post the
    execution, commit on success, and map the service errors to
    409 (conflict) / 422 (validation) / 404 (unknown trade)."""
    try:
        with db() as conn:
            outcome, row = add_fn(
                conn, trade_id, **payload.model_dump())
            if outcome == "ok":
                conn.commit()
    except BaselineChoiceRequired as e:
        _raise_baseline_choice(e)
    except ExecutionConflictError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except LinkageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail=not_found_detail)
    emit_event(event_name, id=trade_id, code=row["code"])
    return _display_out(out_fn, row)

def _preview_correction(preview_fn, trade_id, payload, *,
                        not_found_detail):
    """Shared flow for buy/sale correction previews: map the
    service outcome to 200 / 404 and validation to 422."""
    try:
        with db() as conn:
            outcome, result = preview_fn(
                conn, trade_id, **payload.model_dump())
    except LinkageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail=not_found_detail)
    return result

def _apply_correction_endpoint(apply_fn, trade_id, payload, *,
                               not_found_detail, event_name):
    """Shared flow for buy/sale correction applications: commit
    on success (204), map validation to 422 and an unknown trade
    to 404."""
    try:
        with db() as conn:
            outcome = apply_fn(conn, trade_id, **payload.model_dump())
            if outcome == "ok":
                conn.commit()
    except LinkageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail=not_found_detail)
    emit_event(event_name, id=trade_id)
    return None

@router.post("/api/v1/buys/{lot_id}/correction-preview",
          response_model=CorrectionPreviewOut, tags=["buys"])
def api_buys_correction_preview(lot_id: int, payload: CorrectionIn):
    return _preview_correction(
        preview_buy_correction, lot_id, payload,
        not_found_detail="buy lot not found")

@router.post("/api/v1/buys/{lot_id}/corrections", status_code=204,
          tags=["buys"])
def api_buys_correction_apply(lot_id: int, payload: CorrectionIn):
    return _apply_correction_endpoint(
        apply_buy_correction, lot_id, payload,
        not_found_detail="buy lot not found",
        event_name="history.buy_corrected")

@router.post("/api/v1/buys/{lot_id}/executions", response_model=BuyOut,
          tags=["buys"])
def api_buys_add_execution(lot_id: int, payload: ExecutionIn):
    return _add_execution(
        add_buy_execution, lot_id, payload,
        not_found_detail="buy lot not found",
        event_name="history.buy_execution_added", out_fn=_buy_out)

@router.post("/api/v1/buys/{lot_id}/delete-preview",
          response_model=TradeDeletePreviewOut, tags=["buys"])
def api_buys_delete_preview(lot_id: int):
    with db() as conn:
        outcome, preview = preview_delete_buy(conn, lot_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="buy lot not found")
    return preview

@router.delete("/api/v1/buys/{lot_id}", status_code=204, tags=["buys"])
def api_buys_delete(lot_id: int):
    with db() as conn:
        outcome = delete_buy(conn, lot_id)
        if outcome == "deleted":
            conn.commit()
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="buy lot not found")
    emit_event("history.buy_deleted", id=lot_id)
    return None

@router.get("/api/v1/sales", response_model=list[SaleOut], tags=["sales"])
def api_sales_list():
    with db() as conn:
        rows = conn.execute(
            "SELECT sales.*, COALESCE(stocks.name, sales.name) AS name"
            " FROM sales"
            " LEFT JOIN stocks ON stocks.code = sales.code"
            " ORDER BY sales.order_start_date DESC NULLS LAST, sales.id DESC"
        ).fetchall()
    return [_sale_out(r) for r in rows]

@router.post("/api/v1/sales", status_code=201, response_model=SaleOut, tags=["sales"])
def api_sales_create(payload: SaleIn):
    # The name is filled in exactly as for buys (see
    # _resolve_trade_name). For a sale linked to holdings the buy
    # price and the profit are always the derived values, even
    # when supplied explicitly (create_sale re-reads the row after
    # the rebuild recalculates them, Issue #588); an unlinked sale
    # keeps what was supplied, derived in create_sale when it was
    # not.
    name, fetched = _resolve_trade_name(payload.code, payload.name)
    try:
        with db() as conn:
            if fetched is not None:
                upsert_stock_info(conn, payload.code, fetched[0],
                                  fetched[1], fetched[2])
                save_resolved_snapshot(conn, payload.code, fetched[3])
            kwargs = payload.model_dump()
            kwargs["name"] = name
            row = create_sale(conn, **kwargs)
            conn.commit()
    except BaselineChoiceRequired as e:
        _raise_baseline_choice(e)
    except LinkageError as e:
        # The executed shares exceed the holding for the named
        # account: the sale itself is not registered either.
        raise HTTPException(status_code=422, detail=str(e))
    attrs = dict(id=row["id"], code=row["code"], status=row["status"])
    if row["profit"] is not None:
        attrs["profit"] = float(row["profit"])
    emit_event("history.sell_created", **attrs)
    return _sale_out(row)

@router.post("/api/v1/sales/{sale_id}/cancel", response_model=SaleOut, tags=["sales"])
def api_sales_cancel(sale_id: int):
    with db() as conn:
        outcome, row = cancel_sale(conn, sale_id)
        if outcome == "ok":
            conn.commit()
    _raise_for_cancel_outcome(outcome, not_found_detail="sale not found")
    emit_event("history.sell_cancelled", id=sale_id, code=row["code"])
    return _display_out(_sale_out, row)

@router.post("/api/v1/sales/{sale_id}/correction-preview",
          response_model=CorrectionPreviewOut, tags=["sales"])
def api_sales_correction_preview(sale_id: int, payload: CorrectionIn):
    return _preview_correction(
        preview_sale_correction, sale_id, payload,
        not_found_detail="sale not found")

@router.post("/api/v1/sales/{sale_id}/corrections", status_code=204,
          tags=["sales"])
def api_sales_correction_apply(sale_id: int, payload: CorrectionIn):
    return _apply_correction_endpoint(
        apply_sale_correction, sale_id, payload,
        not_found_detail="sale not found",
        event_name="history.sell_corrected")

@router.post("/api/v1/sales/{sale_id}/executions",
          response_model=SaleOut, tags=["sales"])
def api_sales_add_execution(sale_id: int, payload: ExecutionIn):
    return _add_execution(
        add_sale_execution, sale_id, payload,
        not_found_detail="sale not found",
        event_name="history.sell_execution_added", out_fn=_sale_out)

@router.post("/api/v1/sales/{sale_id}/delete-preview",
          response_model=TradeDeletePreviewOut, tags=["sales"])
def api_sales_delete_preview(sale_id: int):
    with db() as conn:
        outcome, preview = preview_delete_sale(conn, sale_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="sale not found")
    return preview

@router.delete("/api/v1/sales/{sale_id}", status_code=204, tags=["sales"])
def api_sales_delete(sale_id: int):
    with db() as conn:
        outcome = delete_sale(conn, sale_id)
        if outcome == "deleted":
            conn.commit()
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="sale not found")
    emit_event("history.sell_deleted", id=sale_id)
    return None
