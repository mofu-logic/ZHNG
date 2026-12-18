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
from contextlib import asynccontextmanager
from datetime import date, datetime

import httpx
from fastapi import FastAPI

from app import fetch_service
from app.quotations.service import quotation_watcher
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
from app.routes.ai_ir_checks import router as _ai_ir_router
from app.routes.pages.data import make_router as _make_data_router
from app.routes.system import install_request_logging, mount_static
from app.routes.system import router as _system_router
from app.routes.assets import router as _assets_router
from app.routes.expenses import router as _expenses_router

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
    # 株式相場表の取り込み（Issue #502）: 東証PDFのフォルダ監視と
    # 名証・福証・札証の日報クロール。夜間バッチとは独立に回す。
    # テストでは実ネットワークへ出ないよう環境変数で止められる。
    quotation_task = None
    if os.environ.get("QUOTATION_WATCHER_DISABLED") != "1":
        quotation_task = asyncio.create_task(quotation_watcher(db=db))
    yield
    task.cancel()
    if quotation_task is not None:
        quotation_task.cancel()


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


mount_static(app)

# /api/v1 is the single interface for trades, the dividend/benefit
# master and the settings: the web UI uses it, and future external
# integrations use the same paths and shapes. Writes go through the
# service layer, so derivations and log events are identical
# no matter which client calls.
app.include_router(_pages_router)
app.include_router(_trades_router)
app.include_router(_holdings_router)
app.include_router(_stock_events_router)
app.include_router(_master_router)
app.include_router(_ai_router)
app.include_router(_ai_tpl_router)
app.include_router(_ai_consult_router)
app.include_router(_ai_ir_router)
app.include_router(_system_router)
app.include_router(_assets_router)
app.include_router(_expenses_router)
# データ更新画面は取得ロックと fetch_all の現在の実体を引く必要が
# あるため、getter を注入して組み立てる（routes/pages/data.py）。
app.include_router(
    _make_data_router(
        get_fetch_lock=lambda: _fetch_lock,
        get_fetch_all=lambda: fetch_all,
    )
)

install_request_logging(app, tracer)
