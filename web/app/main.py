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
    HTTPException,
    Request,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import fetch_service
from app.config import DATABASE_URL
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
    broker_exists,
    broker_reference_counts,
    broker_reference_summary,
    candidate_exists,
    create_broker,
    delete_broker,
    delete_candidate,
    get_benefit_memo_row,
    list_benefit_memo_rows,
    list_brokers,
    list_candidate_rows,
    register_candidate,
    rename_broker,
    update_benefit,
    update_candidate,
    upsert_benefit_memo,
)
from app.schemas import (
    BenefitIn,
    BenefitMemoIn,
    BenefitMemoOut,
    BenefitOut,
    BrokerIn,
    BrokerOut,
    CandidateIn,
    CandidateOut,
    CandidatePreviewOut,
    CandidateUpdateIn,
    SettingsIn,
    SettingsOut,
)
from app.settings import (
    app_config,
    prune_app_logs,
    settings_full_view,
    update_settings,
)

from app.routes.pages import _prev_trading_date
from app.routes.pages import router as _pages_router
from app.routes.serializers import (
    _benefit_memo_out,
    _benefit_out,
    _buy_out,
    _candidate_out,
    _date_out,
    _holding_event_out,
    _holding_out,
    _sale_out,
)
from app.routes.trades import (
    _add_execution,
    _apply_correction_endpoint,
    _fetch_stock_info,
    _preview_correction,
    _raise_baseline_choice,
    _raise_for_cancel_outcome,
    _resolve_trade_name,
    api_buys_add_execution,
    api_buys_cancel,
    api_buys_correction_apply,
    api_buys_correction_preview,
    api_buys_create,
    api_buys_delete,
    api_buys_delete_preview,
    api_buys_list,
    api_sales_add_execution,
    api_sales_cancel,
    api_sales_correction_apply,
    api_sales_correction_preview,
    api_sales_create,
    api_sales_delete,
    api_sales_delete_preview,
    api_sales_list,
)
from app.routes.trades import router as _trades_router
from app.routes.holdings import (
    _import_baseline_date,
    _require_registered_broker,
    api_holding_event_correction_apply,
    api_holding_event_correction_preview,
    api_holdings_align,
    api_holdings_create,
    api_holdings_events,
    api_holdings_import,
    api_stock_events_create,
    api_stock_events_delete,
    api_stock_events_delete_preview,
)
from app.routes.holdings import router as _holdings_router
from app.templating import templates

# formatting.py / yahoo.py / config.py / db.py / settings.py /
# fetch_service.py へ移したもののうち、main.py 内のコードでは直接
# 使わないものもテストが app.main 経由で import しているため、
# ここで再エクスポートする。__all__ に載せることで未使用 import
# として lint に指摘されないようにする。httpx はテストが
# main.httpx.AsyncClient をフェイクに差し替えるための接点で、
# suffix_for_market はテストが市場→サフィックスを直接検証する
# ための接点で、parse_* は Yahoo ページのパースをテストが直接
# 検証するための接点である。routes/serializers.py /
# routes/trades.py / routes/holdings.py へ移したシリアライザ・
# ハンドラ・ヘルパーも同じ理由でここで再エクスポートする
# （#78 単位2b-1）。datetime は tests/conftest.py の
# freeze_fetch_time が差し替えるための接点として残す（datetime の
# 実利用箇所は routes/holdings.py の _import_baseline_date で、
# freeze_fetch_time はそちらの datetime もあわせて差し替える）。
__all__ = [
    "SCHEMA",
    "_add_execution",
    "_apply_correction_endpoint",
    "_benefit_memo_out",
    "_benefit_out",
    "_buy_out",
    "_candidate_out",
    "_date_out",
    "_fetch_stock_info",
    "_holding_event_out",
    "_holding_out",
    "_import_baseline_date",
    "_prev_trading_date",
    "_preview_correction",
    "_raise_baseline_choice",
    "_raise_for_cancel_outcome",
    "_require_registered_broker",
    "_resolve_trade_name",
    "_sale_out",
    "api_buys_add_execution",
    "api_buys_cancel",
    "api_buys_correction_apply",
    "api_buys_correction_preview",
    "api_buys_create",
    "api_buys_delete",
    "api_buys_delete_preview",
    "api_buys_list",
    "api_holding_event_correction_apply",
    "api_holding_event_correction_preview",
    "api_holdings_align",
    "api_holdings_create",
    "api_holdings_events",
    "api_holdings_import",
    "api_sales_add_execution",
    "api_sales_cancel",
    "api_sales_correction_apply",
    "api_sales_correction_preview",
    "api_sales_create",
    "api_sales_delete",
    "api_sales_delete_preview",
    "api_sales_list",
    "api_stock_events_create",
    "api_stock_events_delete",
    "api_stock_events_delete_preview",
    "fnum",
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
    "date",
    "datetime",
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
app.include_router(_trades_router)
app.include_router(_holdings_router)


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
