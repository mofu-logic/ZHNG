"""Stock portfolio dashboard.

Data model mirrors the user's spreadsheet:
- holdings: broker snapshot rows (stock x account type) - the source of truth
- buy_lots / sales: trade history incl. unfilled orders and partial fills
- dividend_benefits: per-stock dividend (announced value), benefit, judgment memo
- price_points: fetched price history; the latest row per code is the current price
Indicators are computed on read, reproducing the View sheet formulas.
"""
import asyncio
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import date, datetime

import httpx
from fastapi import (
    BackgroundTasks,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import fetch_service
from app.config import DATABASE_URL, JST
from app.db import SCHEMA, db, initialize_database
from app.formatting import (
    fnum,
    fmt_pct,
    fmt_pct_signed,
    fmt_pct_value,
    fmt_price,
    fmt_signed,
    fmt_yen,
    round_half_up,
)
from app.observability import (
    OtelBridgeHandler,
    configure_otlp,
    emit_event,
    setup_observability,
)
from app.yahoo import (
    fetch_one_quote,
    parse_index_page,
    parse_jp_page,
    parse_profile_page,
    suffix_for_market,
)
from app.services import (
    IMPORT_FIELDS,
    ImportFormatError,
    ImportRowError,
    BaselineChoiceRequired,
    ExecutionConflictError,
    LinkageError,
    add_buy_execution,
    add_sale_execution,
    align_holding,
    apply_baseline_correction,
    apply_buy_correction,
    apply_sale_correction,
    preview_baseline_correction,
    preview_buy_correction,
    preview_sale_correction,
    apply_import_baseline,
    broker_exists,
    broker_reference_counts,
    broker_reference_summary,
    create_broker,
    delete_broker,
    list_brokers,
    rename_broker,
    buy_linkage_applies,
    cancel_buy,
    cancel_sale,
    candidate_exists,
    create_buy,
    create_holding,
    create_sale,
    create_code_change_stock_event,
    create_other_acquisition_stock_event,
    create_stock_event,
    create_transfer_stock_event,
    delete_stock_event,
    preview_delete_stock_event,
    preview_delete_buy,
    preview_delete_sale,
    derive_trade_status,
    decode_import_text,
    delete_buy,
    delete_candidate,
    delete_sale,
    get_benefit_memo_row,
    get_holding,
    list_benefit_memo_rows,
    list_holding_events,
    list_candidate_rows,
    parse_import_row,
    register_candidate,
    resolve_import_rows,
    update_benefit,
    update_candidate,
    upsert_benefit_memo,
    upsert_stock_info,
)
from app.schemas import (
    BuyIn,
    SaleIn,
    StockEventIn,
    ExecutionIn,
    CorrectionIn,
    BaselineCorrectionIn,
    TradeDeletePreviewOut,
    CorrectionPreviewOut,
    BenefitIn,
    SettingsIn,
    BuyOut,
    SaleOut,
    BenefitOut,
    SettingsOut,
    HoldingIn,
    HoldingOut,
    HoldingEventOut,
    HoldingImportFailureOut,
    HoldingImportDiscrepancyOut,
    HoldingImportOut,
    HoldingAlignIn,
    BenefitMemoIn,
    BenefitMemoOut,
    CandidateIn,
    CandidateOut,
    CandidateUpdateIn,
    CandidatePreviewOut,
    BrokerIn,
    BrokerOut,
)
from app.settings import (
    app_config,
    prune_app_logs,
    settings_full_view,
    update_settings,
)

from app.routes.pages import (
    _benefit_memo_out,
    _candidate_out,
    _date_out,
    _prev_trading_date,
)
from app.routes.pages import router as _pages_router
from app.templating import templates

# formatting.py / yahoo.py / config.py / db.py / settings.py /
# fetch_service.py へ移したもののうち、main.py 内のコードでは直接
# 使わないものもテストが app.main 経由で import しているため、
# ここで再エクスポートする。__all__ に載せることで未使用 import
# として lint に指摘されないようにする。httpx はテストが
# main.httpx.AsyncClient をフェイクに差し替えるための接点で、
# suffix_for_market はテストが市場→サフィックスを直接検証する
# ための接点で、parse_* は Yahoo ページのパースをテストが直接
# 検証するための接点である。
__all__ = [
    "SCHEMA",
    "fmt_pct",
    "fmt_pct_signed",
    "fmt_pct_value",
    "fmt_price",
    "fmt_signed",
    "fmt_yen",
    "httpx",
    "parse_index_page",
    "parse_jp_page",
    "parse_profile_page",
    "round_half_up",
    "suffix_for_market",
]

tracer = setup_observability(DATABASE_URL)

logger = logging.getLogger("stock-app")
if not logger.handlers:
    # Records are bridged into the OpenTelemetry logs pipeline
    # (structured JSON on stdout + the app_logs table). See
    # app/observability.py.
    logger.addHandler(OtelBridgeHandler())
    logger.setLevel(logging.INFO)
    logger.propagate = False




# ---------------------------------------------------------------- price fetch
# 取得パイプラインの実装は app/fetch_service.py にある。main.py には
# 画面・テストが app.main 経由で触る接点だけを残す。
# db() と _fetch_lock は main.py の名前空間で差し替えられる
# (tests/test_fetch.py が main.db / main._fetch_lock を差し替えて
# 取得の失敗・ロックを再現する) ため、fetch_all / _finish_run は
# ここで薄く包み、呼び出し時点の db とロックを fetch_service へ
# 渡す。手動取得 (/fetch) と夜間バッチ (scheduler) が同じロックを
# 共有する、という振る舞いは変わらない。
_fetch_lock = asyncio.Lock()


async def fetch_all(note="manual"):
    """手動・夜間を問わず全銘柄を取得する。実装は fetch_service 側。"""
    return await fetch_service.fetch_all(note, db=db, lock=_fetch_lock)


async def _finish_run(run_id, ok, ng, first_error):
    """取得 run の完了を記録する。実装は fetch_service 側。"""
    return await fetch_service._finish_run(
        run_id, ok, ng, first_error, db=db
    )


@asynccontextmanager
async def lifespan(app):
    with db() as conn:
        stale_runs = initialize_database(conn)
        if stale_runs:
            logger.warning("closed %s stale fetch run(s) at startup", stale_runs)
        # Operation logs are kept for the configured retention period,
        # and the OTel integration follows the stored settings.
        config = app_config(conn)
        prune_app_logs(conn, config["log_retention_days"])
        conn.commit()
    configure_otlp(config["otel_enabled"], config["otel_endpoint"])
    emit_event("app.started")
    task = asyncio.create_task(fetch_service.scheduler(db=db, lock=_fetch_lock))
    yield
    task.cancel()


app = FastAPI(
    lifespan=lifespan,
    docs_url=None,  # served by the gated routes below
    redoc_url=None,
    title="株式ポートフォリオ API",
    version="1.0.0",
    description=(
        "取引履歴・配当・優待マスタ・設定の登録／更新／参照を行う "
        "JSON API（/api/v1）。画面と外部連携で同一の IF を使う。"
        "このドキュメントは OpenAPI 仕様として /openapi.json でも取得できる。"
    ),
)

# Shared stylesheet (web/app/static/app.css, DESIGN.md section 9):
# the common CSS lives in one static file instead of an inline
# <style> block in base.html, and pages link it at /static/app.css.
app.mount(
    "/static",
    StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")),
    name="static",
)

app.include_router(_pages_router)


def _swagger_enabled():
    with db() as conn:
        return app_config(conn)["swagger_enabled"]


@app.get("/docs", include_in_schema=False)
def swagger_ui():
    """Swagger UI, served only while the developer switch
    (settings: swagger_enabled) is on. /openapi.json itself stays
    available: it is the machine-readable spec for integrations."""
    if not _swagger_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    from fastapi.openapi.docs import get_swagger_ui_html

    return get_swagger_ui_html(
        openapi_url="/openapi.json", title=f"{app.title} - Swagger UI"
    )


@app.get("/redoc", include_in_schema=False)
def redoc_ui():
    if not _swagger_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    from fastapi.openapi.docs import get_redoc_html

    return get_redoc_html(
        openapi_url="/openapi.json", title=f"{app.title} - ReDoc"
    )


@app.middleware("http")
async def request_logging(request: Request, call_next):
    path = request.url.path
    if path in ("/healthz", "/api/fetch-status"):
        # Health checks and the data page's polling would flood the log.
        return await call_next(request)
    start = time.perf_counter()
    with tracer.start_as_current_span(f"{request.method} {path}"):
        response = await call_next(request)
        emit_event(
            "http.request",
            method=request.method,
            path=path,
            status=response.status_code,
            duration_ms=round((time.perf_counter() - start) * 1000, 1),
        )
        return response


# ---------------------------------------------------------------- JSON API
# /api/v1 is the single interface for trades, the dividend/benefit
# master and the settings: the web UI uses it, and future external
# integrations use the same paths and shapes. Writes go through the
# service layer above, so derivations and log events are identical
# no matter which client calls.




def _buy_out(r):
    return dict(
        id=r["id"], code=r["code"], name=r["name"],
        avg_price=fnum(r["avg_price"]), shares=r["shares"],
        purchase_date=_date_out(r["purchase_date"]), policy=r["policy"],
        trigger_note=r["trigger_note"], note=r["note"],
        status=derive_trade_status(
            r["shares"], r["executed_shares"], r["status"]),
        account_type=r["account_type"], cancelled_at=r["cancelled_at"],
        order_start_date=_date_out(r["order_start_date"]),
        executed_date=_date_out(r["executed_date"]),
        executed_shares=r["executed_shares"],
        broker=r.get("broker"),
    )


def _sale_out(r):
    return dict(
        id=r["id"], code=r["code"], name=r["name"],
        buy_price=fnum(r["buy_price"]),
        sell_price=fnum(r["sell_price"]), sell_shares=r["sell_shares"],
        executed_shares=r["executed_shares"],
        order_start_date=_date_out(r["order_start_date"]),
        executed_date=_date_out(r["executed_date"]),
        profit=fnum(r["profit"]),
        status=derive_trade_status(
            r["sell_shares"], r["executed_shares"], r["status"]),
        memo=r["memo"],
        account_type=r["account_type"], cancelled_at=r["cancelled_at"],
        broker=r.get("broker"),
    )


def _benefit_out(r):
    return dict(
        code=r["code"], name=r.get("name"),
        dividend_forecast=fnum(r["dividend_forecast"]),
        dividend_auto=fnum(r["dividend_auto"]),
        benefit_value=fnum(r["benefit_value"]),
        benefit_desc=r["benefit_desc"],
        funding_target=r["funding_target"],
        judgment_on=_date_out(r["judgment_on"]),
        judgment_note=r["judgment_note"],
        policy=r["policy"],
        created_on=_date_out(r["created_on"]),
    )


def _holding_out(r):
    return dict(
        id=r["id"], code=r["code"], name=r.get("name"),
        account_type=r["account_type"],
        avg_price=fnum(r["avg_price"]), shares=r["shares"],
        broker=r.get("broker"),
    )


def _holding_event_out(r):
    return dict(
        id=r["id"], code=r["code"], account_type=r["account_type"],
        kind=r["kind"], source_type=r["source_type"],
        source_id=r["source_id"], delta_shares=r["delta_shares"],
        shares_before=r["shares_before"], shares_after=r["shares_after"],
        avg_price_before=fnum(r["avg_price_before"]),
        avg_price_after=fnum(r["avg_price_after"]),
        reverses_event_id=r["reverses_event_id"],
        created_at=r["created_at"],
        broker=r.get("broker"),
        event_date=_date_out(r.get("event_date")),
        abs_shares=r.get("abs_shares"),
        abs_avg_price=fnum(r.get("abs_avg_price")),
        price=fnum(r.get("price")),
        corrects_event_id=r.get("corrects_event_id"),
        voided_at=r.get("voided_at"),
        not_in_baseline=bool(r.get("not_in_baseline")),
        ratio=fnum(r.get("ratio")),
        event_group_id=r.get("event_group_id"),
    )


def _raise_baseline_choice(e):
    """Turn a service-layer baseline choice into the 409 response:
    the choice figures ride in detail (spec 3.5)."""
    choice = dict(e.choice)
    choice["baseline_date"] = _date_out(choice["baseline_date"])
    raise HTTPException(status_code=409, detail=choice)


@app.get("/api/v1/buys", response_model=list[BuyOut], tags=["buys"])
def api_buys_list():
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM buy_lots ORDER BY executed_date DESC NULLS LAST, id DESC"
        ).fetchall()
    return [_buy_out(r) for r in rows]


def _fetch_stock_info(code):
    """Fetch (name, market) for one code from Yahoo, the same way
    purchase-candidate registration does. A code that cannot be
    fetched at all is a 502; the caller registers nothing then."""
    try:
        market, name, price, fields = asyncio.run(fetch_one_quote(code, allow_no_price=True))
    except RuntimeError as e:
        raise HTTPException(
            status_code=502,
            detail=f"銘柄情報を取得できませんでした: {e}",
        )
    return (name or code), market


def _resolve_trade_name(code, supplied_name, *, fetch_unknown=False):
    """Resolve the name a buy or sale is recorded with.

    Returns (name, fetched): fetched is the (name, market) pair the
    caller must register in the stock master, or None when nothing
    was fetched. An explicitly supplied name wins as-is. Without
    one, the stock master's name fills in; a code the master does
    not know (or knows without a name) is fetched from Yahoo, and a
    fetch failure aborts the registration with a 502 so nothing is
    stored. fetch_unknown additionally fetches an unknown code when
    a name was supplied: a linked buy needs the master row (market
    included) either way, because a row created from the supplied
    name alone would have no market and fail every nightly fetch.
    """
    with db() as conn:
        master = conn.execute(
            "SELECT name FROM stocks WHERE code = %s", (code,)
        ).fetchone()
    if supplied_name is not None:
        if fetch_unknown and master is None:
            return supplied_name, _fetch_stock_info(code)
        return supplied_name, None
    if master is not None and master["name"]:
        return master["name"], None
    fetched = _fetch_stock_info(code)
    return fetched[0], fetched


@app.post("/api/v1/buys", status_code=201, response_model=BuyOut, tags=["buys"])
def api_buys_create(payload: BuyIn):
    # The server fills the name in when none was supplied (stock
    # master, or Yahoo for an unknown code); a linked buy fetches an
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
            if fetched is not None:
                upsert_stock_info(conn, payload.code, fetched[0], fetched[1])
            kwargs = payload.model_dump()
            kwargs["name"] = name
            row = create_buy(conn, **kwargs)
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


@app.post("/api/v1/buys/{lot_id}/cancel", response_model=BuyOut, tags=["buys"])
def api_buys_cancel(lot_id: int):
    with db() as conn:
        outcome, row = cancel_buy(conn, lot_id)
        if outcome == "ok":
            conn.commit()
    _raise_for_cancel_outcome(outcome, not_found_detail="buy lot not found")
    emit_event("history.buy_cancelled", id=lot_id, code=row["code"])
    return _buy_out(row)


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
    return out_fn(row)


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


@app.post("/api/v1/buys/{lot_id}/correction-preview",
          response_model=CorrectionPreviewOut, tags=["buys"])
def api_buys_correction_preview(lot_id: int, payload: CorrectionIn):
    return _preview_correction(
        preview_buy_correction, lot_id, payload,
        not_found_detail="buy lot not found")


@app.post("/api/v1/buys/{lot_id}/corrections", status_code=204,
          tags=["buys"])
def api_buys_correction_apply(lot_id: int, payload: CorrectionIn):
    return _apply_correction_endpoint(
        apply_buy_correction, lot_id, payload,
        not_found_detail="buy lot not found",
        event_name="history.buy_corrected")


@app.post("/api/v1/buys/{lot_id}/executions", response_model=BuyOut,
          tags=["buys"])
def api_buys_add_execution(lot_id: int, payload: ExecutionIn):
    return _add_execution(
        add_buy_execution, lot_id, payload,
        not_found_detail="buy lot not found",
        event_name="history.buy_execution_added", out_fn=_buy_out)


@app.post("/api/v1/buys/{lot_id}/delete-preview",
          response_model=TradeDeletePreviewOut, tags=["buys"])
def api_buys_delete_preview(lot_id: int):
    with db() as conn:
        outcome, preview = preview_delete_buy(conn, lot_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="buy lot not found")
    return preview


@app.delete("/api/v1/buys/{lot_id}", status_code=204, tags=["buys"])
def api_buys_delete(lot_id: int):
    with db() as conn:
        outcome = delete_buy(conn, lot_id)
        if outcome == "deleted":
            conn.commit()
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="buy lot not found")
    emit_event("history.buy_deleted", id=lot_id)
    return None


@app.get("/api/v1/sales", response_model=list[SaleOut], tags=["sales"])
def api_sales_list():
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM sales ORDER BY order_start_date DESC NULLS LAST, id DESC"
        ).fetchall()
    return [_sale_out(r) for r in rows]


@app.post("/api/v1/sales", status_code=201, response_model=SaleOut, tags=["sales"])
def api_sales_create(payload: SaleIn):
    # The name is filled in exactly as for buys (see
    # _resolve_trade_name); the buy price and the profit are derived
    # in create_sale when they were not supplied.
    name, fetched = _resolve_trade_name(payload.code, payload.name)
    try:
        with db() as conn:
            if fetched is not None:
                upsert_stock_info(conn, payload.code, fetched[0], fetched[1])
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


@app.post("/api/v1/sales/{sale_id}/cancel", response_model=SaleOut, tags=["sales"])
def api_sales_cancel(sale_id: int):
    with db() as conn:
        outcome, row = cancel_sale(conn, sale_id)
        if outcome == "ok":
            conn.commit()
    _raise_for_cancel_outcome(outcome, not_found_detail="sale not found")
    emit_event("history.sell_cancelled", id=sale_id, code=row["code"])
    return _sale_out(row)


@app.post("/api/v1/sales/{sale_id}/correction-preview",
          response_model=CorrectionPreviewOut, tags=["sales"])
def api_sales_correction_preview(sale_id: int, payload: CorrectionIn):
    return _preview_correction(
        preview_sale_correction, sale_id, payload,
        not_found_detail="sale not found")


@app.post("/api/v1/sales/{sale_id}/corrections", status_code=204,
          tags=["sales"])
def api_sales_correction_apply(sale_id: int, payload: CorrectionIn):
    return _apply_correction_endpoint(
        apply_sale_correction, sale_id, payload,
        not_found_detail="sale not found",
        event_name="history.sell_corrected")


@app.post("/api/v1/holding-events/{event_id}/correction-preview",
          response_model=CorrectionPreviewOut, tags=["holdings"])
def api_holding_event_correction_preview(event_id: int, payload: BaselineCorrectionIn):
    return _preview_correction(
        preview_baseline_correction, event_id, payload,
        not_found_detail="holding event not found")


@app.post("/api/v1/holding-events/{event_id}/corrections", status_code=204,
          tags=["holdings"])
def api_holding_event_correction_apply(event_id: int, payload: BaselineCorrectionIn):
    return _apply_correction_endpoint(
        apply_baseline_correction, event_id, payload,
        not_found_detail="holding event not found",
        event_name="holding.baseline_corrected")


@app.post("/api/v1/sales/{sale_id}/executions",
          response_model=SaleOut, tags=["sales"])
def api_sales_add_execution(sale_id: int, payload: ExecutionIn):
    return _add_execution(
        add_sale_execution, sale_id, payload,
        not_found_detail="sale not found",
        event_name="history.sell_execution_added", out_fn=_sale_out)


@app.post("/api/v1/sales/{sale_id}/delete-preview",
          response_model=TradeDeletePreviewOut, tags=["sales"])
def api_sales_delete_preview(sale_id: int):
    with db() as conn:
        outcome, preview = preview_delete_sale(conn, sale_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="sale not found")
    return preview


@app.delete("/api/v1/sales/{sale_id}", status_code=204, tags=["sales"])
def api_sales_delete(sale_id: int):
    with db() as conn:
        outcome = delete_sale(conn, sale_id)
        if outcome == "deleted":
            conn.commit()
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="sale not found")
    emit_event("history.sell_deleted", id=sale_id)
    return None


@app.post("/api/v1/holdings", status_code=201, response_model=HoldingOut, tags=["holdings"])
def api_holdings_create(payload: HoldingIn):
    code = payload.code.strip().upper()
    fetched = None
    with db() as conn:
        known = conn.execute(
            "SELECT 1 FROM stocks WHERE code = %s", (code,)
        ).fetchone()
    if known is None:
        # A code the stock master does not know yet is fetched from
        # Yahoo first, like purchase-candidate registration and
        # linked buys; when the fetch fails nothing is registered.
        try:
            market, name, price, fields = asyncio.run(fetch_one_quote(code, allow_no_price=True))
        except RuntimeError as e:
            raise HTTPException(
                status_code=502,
                detail=f"銘柄情報を取得できませんでした: {e}",
            )
        fetched = (name or code, market)
    with db() as conn:
        if fetched is not None:
            upsert_stock_info(conn, code, fetched[0], fetched[1])
        row = create_holding(
            conn, code=code, account_type=payload.account_type,
            avg_price=payload.avg_price, shares=payload.shares,
        )
        conn.commit()
        if row is not None:
            out = _holding_out(get_holding(conn, row["id"]))
        else:
            # A 0-share registration is a 0-share baseline: no
            # holding row remains, so the response is built from
            # the request itself.
            stock = conn.execute(
                "SELECT name FROM stocks WHERE code = %s", (code,)
            ).fetchone()
            out = dict(
                id=0, code=code,
                name=stock["name"] if stock else None,
                account_type=payload.account_type,
                avg_price=None, shares=0, broker=None,
            )
    emit_event("holding.added", id=out["id"], code=code,
               account_type=payload.account_type)
    return out


def _require_registered_broker(broker):
    """The broker a holdings import is scoped to (spec 3.5): it
    is required and must be registered in the brokers master.
    Returns the stripped name; a missing or unregistered broker
    is a 422."""
    broker = (broker or "").strip()
    if not broker:
        raise HTTPException(
            status_code=422,
            detail="証券会社（broker）を指定してください",
        )
    with db() as conn:
        registered = conn.execute(
            "SELECT 1 FROM brokers WHERE name = %s", (broker,)
        ).fetchone()
    if registered is None:
        raise HTTPException(
            status_code=422,
            detail="証券会社が登録されていません。"
            "設定画面で証券会社を登録してください",
        )
    return broker


def _import_baseline_date(as_of_kind, as_of_date):
    """The baseline date for a holdings import, from the as-of
    branch the user picked (spec 3.5): the previous business day
    by default, today, or an explicit date (never in the future).
    An unknown branch, a missing date or a future date is a 422."""
    today = datetime.now(JST).date()
    kind = (as_of_kind or "prev_business_day").strip()
    if kind == "prev_business_day":
        return _prev_trading_date(today, None)
    if kind == "today":
        return today
    if kind == "date":
        raw = (as_of_date or "").strip()
        if not raw:
            raise HTTPException(
                status_code=422,
                detail="日付を指定する場合は as_of_date が必要です",
            )
        try:
            baseline_date = date.fromisoformat(raw)
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail="as_of_date は YYYY-MM-DD 形式で指定してください",
            )
        if baseline_date > today:
            raise HTTPException(
                status_code=422,
                detail="as_of_date に未来の日付は指定できません",
            )
        return baseline_date
    raise HTTPException(
        status_code=422,
        detail="as_of_kind は prev_business_day / today / date"
        " のいずれかを指定してください",
    )


@app.post("/api/v1/holdings/import", response_model=HoldingImportOut, tags=["holdings"])
def api_holdings_import(
    file: UploadFile = File(...),
    code_col: str = Form(...),
    account_type_col: str | None = Form(None),
    avg_price_col: str | None = Form(None),
    shares_col: str | None = Form(None),
    broker: str | None = Form(None),
    as_of_kind: str | None = Form(None),
    as_of_date: str | None = Form(None),
):
    broker = _require_registered_broker(broker)
    baseline_date = _import_baseline_date(as_of_kind, as_of_date)
    specs = {
        "code": code_col,
        "account_type": account_type_col,
        "avg_price": avg_price_col,
        "shares": shares_col,
    }
    mapping = {
        field: specs[field].strip()
        for field in IMPORT_FIELDS
        if specs[field] and specs[field].strip()
    }
    if "code" not in mapping:
        raise HTTPException(
            status_code=422, detail="銘柄コードの列（code_col）が必要です"
        )
    file.file.seek(0)
    text = decode_import_text(file.file.read())
    if text is None:
        raise HTTPException(
            status_code=422,
            detail="ファイルを UTF-8 / Shift_JIS として読み取れませんでした",
        )
    try:
        rows = resolve_import_rows(text, mapping)
    except ImportFormatError as e:
        raise HTTPException(status_code=422, detail=str(e))
    baselines = 0
    failures = []
    discrepancies = []
    for number, cells in rows:
        if "shares" not in mapping:
            # Shares are the core of a baseline: without a mapping
            # for them no row can be imported at all.
            failures.append(HoldingImportFailureOut(
                row=number, reason="株数の対応付け（shares_col）がありません"))
            continue
        try:
            values = parse_import_row(cells)
        except ImportRowError as e:
            failures.append(HoldingImportFailureOut(
                row=number, reason=str(e)))
            continue
        code, account_type = values["code"], values["account_type"]
        if "avg_price" not in values:
            # A baseline carries an absolute average price too:
            # without a mapping the row cannot be placed.
            failures.append(HoldingImportFailureOut(
                row=number,
                reason="平均取得単価の対応付け（avg_price_col）がありません"))
            continue
        with db() as conn:
            known = conn.execute(
                "SELECT 1 FROM stocks WHERE code = %s", (code,)
            ).fetchone()
        fetched = None
        if known is None:
            # Same path as the manual add: a code the stock master
            # does not know is fetched from Yahoo first; when the
            # fetch fails the row fails and nothing is registered.
            try:
                market, name, price, fields = asyncio.run(
                    fetch_one_quote(code, allow_no_price=True))
            except RuntimeError as e:
                failures.append(HoldingImportFailureOut(
                    row=number,
                    reason=f"銘柄情報を取得できませんでした: {e}"))
                continue
            fetched = (name or code, market)
        with db() as conn:
            if fetched is not None:
                upsert_stock_info(conn, code, fetched[0], fetched[1])
            before_shares = apply_import_baseline(
                conn, code=code, account_type=account_type,
                broker=broker, shares=values["shares"],
                avg_price=values["avg_price"],
                event_date=baseline_date,
            )
            conn.commit()
        baselines += 1
        if before_shares != values["shares"]:
            discrepancies.append(HoldingImportDiscrepancyOut(
                code=code, account_type=account_type,
                before_shares=before_shares,
                csv_shares=values["shares"]))
    result = HoldingImportOut(
        baselines=baselines, failed=len(failures),
        failures=failures, discrepancies=discrepancies,
    )
    emit_event("holding.imported", broker=broker,
               baselines=result.baselines, failed=result.failed)
    return result


@app.post("/api/v1/holdings/{id}/align", status_code=204, tags=["holdings"])
def api_holdings_align(id: int, payload: HoldingAlignIn):
    with db() as conn:
        outcome = align_holding(
            conn, id, shares=payload.shares, avg_price=payload.avg_price
        )
        if outcome == "ok":
            conn.commit()
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="holding not found")
    emit_event("holding.aligned", id=id, shares=payload.shares)
    return None


@app.post("/api/v1/stock-events", status_code=201, tags=["stock-events"])
def api_stock_events_create(payload: StockEventIn):
    if payload.kind in ("transfer", "reprice"):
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
    if payload.kind == "code_change":
        if payload.new_code is None or payload.account_type is None \
                or payload.allocated_shares is None:
            raise HTTPException(
                status_code=422,
                detail="新しい銘柄コード・口座・割り当てられた株数が必要です")
        # The new code's name resolves like a trade's (master first,
        # Yahoo otherwise; a fetch failure aborts with 502).
        name, fetched = _resolve_trade_name(payload.new_code, None)
        try:
            with db() as conn:
                if fetched is not None:
                    upsert_stock_info(
                        conn, payload.new_code, fetched[0], fetched[1])
                result = create_code_change_stock_event(
                    conn, code=payload.code, new_code=payload.new_code,
                    account_type=payload.account_type,
                    broker=payload.broker,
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
    if payload.kind == "other_acquisition":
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


@app.post("/api/v1/stock-events/{event_id}/delete-preview",
          tags=["stock-events"])
def api_stock_events_delete_preview(event_id: int):
    with db() as conn:
        outcome, preview = preview_delete_stock_event(conn, event_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404,
                            detail="stock event not found")
    return preview


@app.delete("/api/v1/stock-events/{event_id}", status_code=204,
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


@app.get("/api/v1/holdings/{id}/events", response_model=list[HoldingEventOut], tags=["holdings"])
def api_holdings_events(id: int):
    with db() as conn:
        holding = get_holding(conn, id)
        if holding is not None:
            rows = list_holding_events(
                conn, holding["code"], holding["account_type"],
                holding["broker"],
            )
    if holding is None:
        raise HTTPException(status_code=404, detail="holding not found")
    return [_holding_event_out(r) for r in rows]


@app.get("/api/v1/dividend-benefits", response_model=list[BenefitOut], tags=["dividend-benefits"])
def api_benefits_list():
    with db() as conn:
        rows = conn.execute(
            "SELECT d.*, s.name FROM dividend_benefits d"
            " LEFT JOIN stocks s ON s.code = d.code ORDER BY d.code"
        ).fetchall()
    return [_benefit_out(r) for r in rows]


@app.get("/api/v1/dividend-benefits/{code}", response_model=BenefitOut, tags=["dividend-benefits"])
def api_benefits_get(code: str):
    with db() as conn:
        row = conn.execute(
            "SELECT d.*, s.name FROM dividend_benefits d"
            " LEFT JOIN stocks s ON s.code = d.code WHERE d.code = %s",
            (code,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="dividend benefit not found")
    return _benefit_out(row)


@app.put("/api/v1/dividend-benefits/{code}", response_model=BenefitOut, tags=["dividend-benefits"])
def api_benefits_update(code: str, payload: BenefitIn):
    with db() as conn:
        updated = update_benefit(conn, code, **payload.model_dump(exclude_unset=True))
        if not updated:
            raise HTTPException(
                status_code=404, detail="dividend benefit not found"
            )
        conn.commit()
        row = conn.execute(
            "SELECT d.*, s.name FROM dividend_benefits d"
            " LEFT JOIN stocks s ON s.code = d.code WHERE d.code = %s",
            (code,),
        ).fetchone()
    emit_event("master.updated", code=code)
    return _benefit_out(row)


@app.get("/api/v1/benefit-memos", response_model=list[BenefitMemoOut], tags=["benefit-memos"])
def api_benefit_memos_list():
    with db() as conn:
        rows = list_benefit_memo_rows(conn)
    return [_benefit_memo_out(r) for r in rows]


@app.put("/api/v1/benefit-memos/{code}", response_model=BenefitMemoOut, tags=["benefit-memos"])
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


@app.get("/api/v1/settings", response_model=SettingsOut, tags=["settings"])
def api_settings_get():
    with db() as conn:
        view = settings_full_view(conn)
    return view


@app.put("/api/v1/settings", response_model=SettingsOut, tags=["settings"])
def api_settings_update(payload: SettingsIn):
    with db() as conn:
        values = update_settings(conn, **payload.model_dump())
        # A shorter retention applies immediately, not at next startup.
        prune_app_logs(conn, payload.log_retention_days)
        conn.commit()
        view = settings_full_view(conn)
    emit_event("settings.updated", **values)
    # Toggling the OTel integration takes effect without a restart.
    configure_otlp(payload.otel_enabled, payload.otel_endpoint)
    return view


@app.put("/api/v1/candidates/{code}", response_model=CandidateOut, tags=["candidates"])
def api_candidates_update(code: str, payload: CandidateUpdateIn):
    code = code.strip().upper()
    with db() as conn:
        updated = update_candidate(
            conn, code, **payload.model_dump(exclude_unset=True)
        )
        conn.commit()
        if not updated:
            raise HTTPException(
                status_code=404, detail="購入候補に登録されていません"
            )
        row = [r for r in list_candidate_rows(conn) if r["code"] == code][0]
    emit_event("candidate.updated", code=code)
    return _candidate_out(row)


@app.get("/api/v1/candidates", response_model=list[CandidateOut], tags=["candidates"])
def api_candidates_list():
    with db() as conn:
        rows = list_candidate_rows(conn)
    return [_candidate_out(r) for r in rows]


def _price_or_prev_close(price, fields):
    """The price a candidate is shown / registered with.

    A live price wins as-is. When Yahoo shows no current price,
    the previous close stands in for it and the caller flags the
    substitution so the UI can say so. With neither, there is no
    price to show at all: a 422, shared by preview and create so
    the wording cannot drift between them."""
    if price is not None:
        return price, False
    prev_close = fields.get("前日終値")
    if prev_close is None or prev_close <= 0:
        raise HTTPException(
            status_code=422,
            detail="株価が表示されていません。時間をおいて再度お試しください。",
        )
    return prev_close, True


@app.get("/api/v1/candidates/preview/{code}", response_model=CandidatePreviewOut, tags=["candidates"])
def api_candidates_preview(code: str):
    """Fetch a quote without registering it (the UI shows the stock
    name next to the register button so a mistyped code is caught
    before registration)."""
    code = code.strip().upper()
    if not re.fullmatch(r"[0-9A-Za-z]{4,5}", code):
        raise HTTPException(
            status_code=422, detail="銘柄コードの形式が正しくありません"
        )
    try:
        market, name, price, fields = asyncio.run(fetch_one_quote(code, allow_no_price=True))
    except RuntimeError:
        raise HTTPException(status_code=404, detail="銘柄が見つかりませんでした")
    price, price_is_prev_close = _price_or_prev_close(price, fields)
    return dict(code=code, name=name, close_price=price,
                price_is_prev_close=price_is_prev_close)


@app.post("/api/v1/candidates", status_code=201, response_model=CandidateOut, tags=["candidates"])
def api_candidates_create(payload: CandidateIn):
    code = payload.code.strip().upper()
    with db() as conn:
        if candidate_exists(conn, code):
            raise HTTPException(
                status_code=409,
                detail="この銘柄はすでに購入候補に登録されています",
            )
    # Registration fetches the quote right away; a code that cannot be
    # fetched at all is not registered.
    try:
        market, name, price, fields = asyncio.run(fetch_one_quote(code, allow_no_price=True))
    except RuntimeError as e:
        raise HTTPException(
            status_code=502, detail=f"銘柄情報を取得できませんでした: {e}"
        )
    price, price_is_prev_close = _price_or_prev_close(price, fields)
    if not name:
        name = code  # title parse missed; stocks.name is NOT NULL
    with db() as conn:
        register_candidate(conn, code, market, name)
        # Candidate registration keeps only the price point: no daily
        # snapshot is written for a research stock (Issue #137).
        fetch_service._store_quote(
            conn, code, price, fields, None,
            update_dividend=False, store_snapshot=False,
        )
        conn.commit()
        row = [r for r in list_candidate_rows(conn) if r["code"] == code][0]
    emit_event("candidate.added", code=code, name=name)
    out = _candidate_out(row)
    out["close_price"] = float(price)
    out["price_is_prev_close"] = price_is_prev_close
    return out


@app.delete("/api/v1/candidates/{code}", status_code=204, tags=["candidates"])
def api_candidates_delete(code: str):
    code = code.strip().upper()
    with db() as conn:
        deleted = delete_candidate(conn, code)
        conn.commit()
    if not deleted:
        raise HTTPException(
            status_code=404, detail="購入候補に登録されていません"
        )
    emit_event("candidate.deleted", code=code)
    return None


def _broker_out(name, counts):
    return dict(
        name=name,
        holdings=counts["holdings"],
        buy_lots=counts["buy_lots"],
        sales=counts["sales"],
        holding_events=counts["holding_events"],
    )


def _raise_broker_not_found():
    raise HTTPException(
        status_code=404, detail="証券会社が登録されていません"
    )


def _raise_broker_duplicate():
    raise HTTPException(
        status_code=409,
        detail="この証券会社はすでに登録されています",
    )


@app.get("/api/v1/brokers", response_model=list[BrokerOut], tags=["brokers"])
def api_brokers_list():
    with db() as conn:
        rows = list_brokers(conn)
    return [_broker_out(r["name"], r["references"]) for r in rows]


@app.post("/api/v1/brokers", status_code=201, response_model=BrokerOut, tags=["brokers"])
def api_brokers_create(payload: BrokerIn):
    name = payload.name
    with db() as conn:
        if broker_exists(conn, name):
            _raise_broker_duplicate()
        create_broker(conn, name)
        conn.commit()
        counts = broker_reference_counts(conn, name)
    emit_event("broker.added", name=name)
    return _broker_out(name, counts)


@app.put("/api/v1/brokers/{name}", response_model=BrokerOut, tags=["brokers"])
def api_brokers_rename(name: str, payload: BrokerIn):
    new_name = payload.name
    with db() as conn:
        if not broker_exists(conn, name):
            _raise_broker_not_found()
        if new_name != name and broker_exists(conn, new_name):
            _raise_broker_duplicate()
        rename_broker(conn, name, new_name)
        conn.commit()
        counts = broker_reference_counts(conn, new_name)
    emit_event("broker.renamed", name=name, new_name=new_name)
    return _broker_out(new_name, counts)


@app.delete("/api/v1/brokers/{name}", status_code=204, tags=["brokers"])
def api_brokers_delete(name: str):
    with db() as conn:
        if not broker_exists(conn, name):
            _raise_broker_not_found()
        counts = broker_reference_counts(conn, name)
        if any(counts.values()):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"証券会社「{name}」は使用中のため削除できませんでした"
                    f"（{broker_reference_summary(counts)}）"
                ),
            )
        delete_broker(conn, name)
        conn.commit()
    emit_event("broker.deleted", name=name)
    return None


@app.get("/data", response_class=HTMLResponse)
def data_page(request: Request):
    with db() as conn:
        runs = conn.execute(
            "SELECT * FROM fetch_runs ORDER BY id DESC LIMIT 3"
        ).fetchall()
        prices = conn.execute(
            """
            SELECT DISTINCT ON (p.code) p.code, s.name, p.price, p.captured_at
            FROM price_points p LEFT JOIN stocks s ON s.code = p.code
            ORDER BY p.code, p.captured_at DESC
            """
        ).fetchall()
        daily = conn.execute(
            """
            SELECT snap_date, count(*) AS codes FROM daily_snapshots
            GROUP BY snap_date ORDER BY snap_date DESC LIMIT 3
            """
        ).fetchall()
        fetch_start_time = app_config(conn)["fetch_start_time"]
    fetch_refusal = None
    if runs:
        fetch_refusal = fetch_service.refusal_reason_from_note(
            runs[0]["note"]
        )
    runs_out = []
    for r in runs:
        d = dict(r)
        note = d.get("note") or ""
        d["kind"] = "自動取得" if note.startswith("batch") else "手動取得"
        if d.get("ok_count") is not None:
            d["result"] = f"成功 {d['ok_count']}件 ／ 失敗 {d['ng_count'] or 0}件"
        elif d.get("finished_at") is not None:
            d["result"] = "中断"
        else:
            d["result"] = "―"
        runs_out.append(d)
    return templates.TemplateResponse(
        request,
        "data.html",
        dict(
            runs=runs_out, prices=prices, daily=daily,
            fetching=_fetch_lock.locked(), fetch_start_time=fetch_start_time,
            fetch_refusal=fetch_refusal,
        ),
    )


@app.get("/api/fetch-status")
def fetch_status():
    with db() as conn:
        run = conn.execute(
            "SELECT id, done_count, total_count, ok_count, ng_count, finished_at"
            " FROM fetch_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if run is None:
        return {"running": False}
    return {
        "running": _fetch_lock.locked(),
        "done": run["done_count"] or 0,
        "total": run["total_count"] or 0,
        "ok": run["ok_count"],
        "ng": run["ng_count"],
        "finished": run["finished_at"] is not None,
    }


@app.post("/fetch")
def fetch_now(background: BackgroundTasks):
    background.add_task(fetch_all, "manual")
    return RedirectResponse("/data", status_code=303)


_SEVERITY_NUMBERS = {"DEBUG": 5, "INFO": 9, "WARNING": 13, "ERROR": 17}


@app.get("/logs", response_class=HTMLResponse)
def logs_page(request: Request, severity: str = "", q: str = ""):
    clauses, params = [], []
    if severity in _SEVERITY_NUMBERS:
        clauses.append("severity_number >= %s")
        params.append(_SEVERITY_NUMBERS[severity])
    if q:
        clauses.append("(body ILIKE %s OR attributes::text ILIKE %s)")
        params += [f"%{q}%", f"%{q}%"]
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with db() as conn:
        rows = conn.execute(
            f"SELECT * FROM app_logs{where} ORDER BY id DESC LIMIT 200",
            params,
        ).fetchall()
        log_retention_days = app_config(conn)["log_retention_days"]
    out = []
    for r in rows:
        d = dict(r)
        attrs = d.get("attributes") or {}
        d["attrs_text"] = ", ".join(f"{k}={v}" for k, v in attrs.items())
        d["ts_text"] = r["ts"].strftime("%m-%d %H:%M:%S") if r["ts"] else ""
        out.append(d)
    return templates.TemplateResponse(
        request,
        "logs.html",
        dict(
            rows=out,
            severity=severity,
            q=q,
            log_retention_days=log_retention_days,
        ),
    )


@app.get("/healthz")
def healthz():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}
