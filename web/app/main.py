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
from app.db import db, initialize_database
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
from app.settings import (
    app_config,
    prune_app_logs,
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
)
from app.routes.holdings import router as _holdings_router
from app.routes.stock_events import (
    api_stock_events_create,
    api_stock_events_delete,
    api_stock_events_delete_preview,
)
from app.routes.stock_events import router as _stock_events_router
from app.routes.master import (
    _broker_out,
    _price_or_prev_close,
    _raise_broker_duplicate,
    _raise_broker_not_found,
    api_benefit_memos_list,
    api_benefit_memos_update,
    api_stock_judgments_update,
    api_benefits_create,
    api_benefits_get,
    api_benefits_list,
    api_benefits_update,
    api_brokers_create,
    api_brokers_delete,
    api_brokers_list,
    api_brokers_rename,
    api_candidates_create,
    api_candidates_delete,
    api_candidates_list,
    api_candidates_preview,
    api_candidates_update,
    api_settings_get,
    api_settings_update,
)
from app.routes.master import router as _master_router
from app.routes.ai_settings import router as _ai_router
from app.routes.ai_request_templates import router as _ai_tpl_router
from app.routes.ai_consultations import router as _ai_consult_router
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
# routes/trades.py / routes/holdings.py / routes/stock_events.py /
# routes/master.py へ
# 移したシリアライザ・ハンドラ・ヘルパーも同じ理由でここで
# 再エクスポートする（#78 単位2b-1／2b-2）。datetime は tests/conftest.py の
# freeze_fetch_time が差し替えるための接点として残す（datetime の
# 実利用箇所は routes/holdings.py の _import_baseline_date で、
# freeze_fetch_time はそちらの datetime もあわせて差し替える）。
__all__ = [
    "_add_execution",
    "_apply_correction_endpoint",
    "_benefit_memo_out",
    "_benefit_out",
    "_broker_out",
    "_buy_out",
    "_candidate_out",
    "_date_out",
    "_fetch_stock_info",
    "_holding_event_out",
    "_holding_out",
    "_import_baseline_date",
    "_prev_trading_date",
    "_price_or_prev_close",
    "_preview_correction",
    "_raise_baseline_choice",
    "_raise_broker_duplicate",
    "_raise_broker_not_found",
    "_raise_for_cancel_outcome",
    "_require_registered_broker",
    "_resolve_trade_name",
    "_sale_out",
    "api_benefit_memos_list",
    "api_benefit_memos_update",
    "api_stock_judgments_update",
    "api_benefits_create",
    "api_benefits_get",
    "api_benefits_list",
    "api_benefits_update",
    "api_brokers_create",
    "api_brokers_delete",
    "api_brokers_list",
    "api_brokers_rename",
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
    "api_candidates_create",
    "api_candidates_delete",
    "api_candidates_list",
    "api_candidates_preview",
    "api_candidates_update",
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
    "api_settings_get",
    "api_settings_update",
    "api_stock_events_create",
    "api_stock_events_delete",
    "api_stock_events_delete_preview",
    "fetch_one_quote",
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
        stale_runs, closed_consultations = initialize_database(conn)
        if stale_runs:
            logger.warning("closed %s stale fetch run(s) at startup", stale_runs)
        if closed_consultations:
            logger.warning(
                "closed %s interrupted AI consultation(s) at startup",
                closed_consultations,
            )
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
        "注文と株式イベント・配当・優待マスタ・設定の登録／更新／参照を行う "
        "JSON API（/api/v1）。画面と外部連携で同一の IF を使う。"
        "このドキュメントは OpenAPI 仕様として /openapi.json でも取得できる。"
    ),
)


class NoCacheStaticFiles(StaticFiles):
    """Static files that browsers must revalidate on every load.

    Without Cache-Control, a browser may keep serving a stale copy of
    app.css after a deploy (Issue #100). no-cache forces
    revalidation, and the etag StaticFiles already sends makes that
    cheap: an unchanged file answers 304 instead of the full body.
    """

    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = super().file_response(
            full_path, stat_result, scope, status_code=status_code
        )
        response.headers["Cache-Control"] = "no-cache"
        return response


# Shared stylesheet (web/app/static/app.css, DESIGN.md section 9):
# the common CSS lives in one static file instead of an inline
# <style> block in base.html, and pages link it at /static/app.css.
app.mount(
    "/static",
    NoCacheStaticFiles(
        directory=os.path.join(os.path.dirname(__file__), "static")
    ),
    name="static",
)

app.include_router(_pages_router)
app.include_router(_trades_router)
app.include_router(_holdings_router)
app.include_router(_stock_events_router)
app.include_router(_master_router)
app.include_router(_ai_router)
app.include_router(_ai_tpl_router)
app.include_router(_ai_consult_router)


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




@app.get("/data", response_class=HTMLResponse)
def data_page(request: Request):
    with db() as conn:
        runs = conn.execute(
            "SELECT * FROM fetch_runs ORDER BY id DESC LIMIT 3"
        ).fetchall()
        prices = _latest_prices(conn, None, None)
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


_DATA_SELECT_SQL = """
    SELECT p.code, s.name, p.price, p.captured_at,
           ds.dividend_forecast, ds.dividend_yield
    FROM (SELECT DISTINCT ON (code) code, price, captured_at
          FROM price_points ORDER BY code, captured_at DESC) p
    LEFT JOIN stocks s ON s.code = p.code
    LEFT JOIN (SELECT DISTINCT ON (code) code, dividend_forecast,
                      dividend_yield
               FROM daily_snapshots ORDER BY code, snap_date DESC) ds
      ON ds.code = p.code
"""

# ソート列キー -> ORDER BY 式（ホワイトリスト方式、配当マスタの
# _SORT_SQL と同じ型）。文字列列は C 照合でコードポイント順に合わせる。
# 配当・利回りが無い銘柄の並び位置は NULL の既定の扱いに任せる。
_DATA_SORT_SQL = {
    "code": 'p.code COLLATE "C"',
    "name": 'COALESCE(s.name, \'\') COLLATE "C"',
    "price": "p.price",
    "dividend": "ds.dividend_forecast",
    "dividend_yield": "ds.dividend_yield",
    "captured_at": "p.captured_at",
}


def _data_order_sql(sort_key, sort_dir):
    expr = _DATA_SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY p.code"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    return f" ORDER BY {expr} {direction}, p.code"


def _latest_prices(conn, sort_key, sort_dir):
    """最新の取得値（銘柄ごとの直近の価格と、直近スナップショットの
    配当・利回り）を取得する。既定の並びは銘柄コード順。"""
    return conn.execute(
        _DATA_SELECT_SQL + _data_order_sql(sort_key, sort_dir)
    ).fetchall()


@app.get("/data/rows", response_class=HTMLResponse)
def data_rows(request: Request):
    """ソート条件でサーバ側（DB）を並べ替えた行フラグメント。"""
    qp = request.query_params
    with db() as conn:
        prices = _latest_prices(
            conn, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "data_rows.html", dict(prices=prices),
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


def _log_rows(conn, severity, q):
    """条件に合う直近200件のログを表示行にして返す。

    検索条件の意味と検索範囲（全ログから条件に合う直近200件、
    発生順＝id 降順）は従来の /logs 画面全体の検索と同じ。
    ページ本体の初期表示と行フラグメント（/logs/rows）で共用する。
    """
    clauses, params = [], []
    if severity in _SEVERITY_NUMBERS:
        clauses.append("severity_number >= %s")
        params.append(_SEVERITY_NUMBERS[severity])
    if q:
        clauses.append("(body ILIKE %s OR attributes::text ILIKE %s)")
        params += [f"%{q}%", f"%{q}%"]
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM app_logs{where} ORDER BY id DESC LIMIT 200",
        params,
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        attrs = d.get("attributes") or {}
        if d.get("severity") == "WARN":
            d["severity"] = "WARNING"
        d["attrs_text"] = ", ".join(f"{k}={v}" for k, v in attrs.items())
        d["ts_text"] = r["ts"].strftime("%m-%d %H:%M:%S") if r["ts"] else ""
        out.append(d)
    return out


@app.get("/logs", response_class=HTMLResponse)
def logs_page(request: Request, severity: str = "", q: str = ""):
    with db() as conn:
        out = _log_rows(conn, severity, q)
        log_retention_days = app_config(conn)["log_retention_days"]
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


@app.get("/logs/rows", response_class=HTMLResponse)
def logs_rows(request: Request):
    """フィルタ条件でサーバ側（DB）を絞り込んだ行フラグメント。

    Issue #262 単位H: 条件（severity／q）をクエリで受け取り、
    表の行部分（<tr> 群）の HTML だけを返す。ログの表には
    ソートを付けない（発生順が意味を持つため）。
    """
    qp = request.query_params
    with db() as conn:
        rows = _log_rows(conn, qp.get("severity") or "", qp.get("q") or "")
    return templates.TemplateResponse(
        request, "logs_rows.html", dict(rows=rows),
    )


@app.get("/healthz")
def healthz():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}
