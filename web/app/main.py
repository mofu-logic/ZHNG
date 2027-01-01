"""Stock portfolio dashboard.

Data model mirrors the user's spreadsheet:
- holdings: broker snapshot rows (stock x account type) - the source of truth
- buy_lots / sales: trade history incl. unfilled orders and partial fills
- benefits: benefit facts per stock (the master page lists あり)
- current_prices (VIEW): the latest daily_snapshots close per code,
  as of that date 15:30 JST; the current price
- current_indicators (VIEW): per-item latest dividend/indicator
  values per code, so displays do not blank out between quotation
  import and the nightly reflect (Issue #577)
Indicators are computed on read, reproducing the View sheet formulas.
"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import fetch_service
from app.quotations.service import quotation_watcher
from app.config import DATABASE_URL
from app.db import db, initialize_database
from app.observability import (
    OtelBridgeHandler,
    configure_otlp,
    emit_event,
    setup_observability,
)
from app.settings import (
    app_config,
    prune_app_logs,
)

from app.routes.pages import router as _pages_router
from app.routes.trades import router as _trades_router
from app.routes.holdings import router as _holdings_router
from app.routes.stock_events import router as _stock_events_router
from app.routes.master import router as _master_router
from app.routes.ai_settings import router as _ai_router
from app.routes.ai_request_templates import router as _ai_tpl_router
from app.routes.ai_consultations import router as _ai_consult_router
from app.routes.ai_benefit_fetches import (
    router as _ai_benefit_fetch_router,
)
from app.routes.ai_ir_checks import router as _ai_ir_router
from app.routes.ai_screening import router as _ai_screening_router
from app.routes.system import (
    install_request_logging,
    install_validation_error_handler,
    mount_static,
)
from app.routes.system import router as _system_router
from app.routes.assets import router as _assets_router
from app.routes.expenses import router as _expenses_router
from app.routes.incomes import router as _incomes_router
from app.routes.asset_trend import router as _asset_trend_router
from app.routes.investment_trusts import (
    router as _investment_trusts_router,
)
from app.routes.csv_import_presets import (
    router as _csv_import_presets_router,
)

__all__ = ["app", "fetch_all"]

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
# 渡す。夜間バッチ (scheduler) はこのロックを使う。
_fetch_lock = asyncio.Lock()


async def fetch_all(note="manual"):
    """蓄積データの反映を実行する。実装は fetch_service 側。"""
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
    # 夜間バッチのスケジューラ（01:00 JST固定、Issue #637）。
    # テストでは実取得へ出ないよう環境変数で止められる。
    task = None
    if os.environ.get("SCHEDULER_DISABLED") != "1":
        task = asyncio.create_task(
            fetch_service.scheduler(db=db, lock=_fetch_lock))
    # 株式相場表の取り込み（Issue #502）: 東証PDFのフォルダ監視と
    # 名証・福証・札証の日報クロール。夜間バッチとは独立に回す。
    # テストでは実ネットワークへ出ないよう環境変数で止められる。
    quotation_task = None
    if os.environ.get("QUOTATION_WATCHER_DISABLED") != "1":
        quotation_task = asyncio.create_task(quotation_watcher(db=db))
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
        if quotation_task is not None:
            quotation_task.cancel()


app = FastAPI(
    lifespan=lifespan,
    docs_url=None,  # served by the gated routes below
    redoc_url=None,
    title="FIRE資産管理 API",
    version="1.0.0",
    description=(
        "注文と株式イベント・優待・設定の登録／更新／参照を行う "
        "JSON API（/api/v1）。画面と外部連携で同一の IF を使う。"
        "このドキュメントは OpenAPI 仕様として /openapi.json でも取得できる。"
    ),
)


mount_static(app)
install_validation_error_handler(app)

# /api/v1 is the single interface for trades, benefits
# and the settings: the web UI uses it, and future external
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
app.include_router(_ai_benefit_fetch_router)
app.include_router(_ai_screening_router)
app.include_router(_system_router)
app.include_router(_assets_router)
app.include_router(_expenses_router)
app.include_router(_incomes_router)
app.include_router(_asset_trend_router)
app.include_router(_investment_trusts_router)
app.include_router(_csv_import_presets_router)

install_request_logging(app, tracer)
