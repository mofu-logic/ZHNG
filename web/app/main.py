"""Stock portfolio dashboard.

Data model mirrors the user's spreadsheet:
- holdings: broker snapshot rows (stock x account type) - the source of truth
- buy_lots / sales: trade history incl. unfilled orders and partial fills
- dividend_benefits: per-stock dividend (announced value), benefit, judgment memo
- price_points: fetched price history; the latest row per code is the current price
Indicators are computed on read, reproducing the View sheet formulas.
"""
import asyncio
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Annotated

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
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, StringConstraints, field_validator

from app import fetch_service
from app.derivation import derive_trace
from app.config import ACCOUNT_TYPES, DATABASE_URL, JST
from app.db import SCHEMA, db, initialize_database
from app.formatting import (
    fnum,
    fmt_pct,
    fmt_pct_signed,
    fmt_pct_value,
    fmt_price,
    fmt_signed,
    fmt_yen,
    register_jinja_filters,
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
    BENEFIT_MEMO_FIELDS,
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
    correction_dialog_defaults,
    apply_sale_correction,
    preview_baseline_correction,
    preview_buy_correction,
    preview_sale_correction,
    apply_import_baseline,
    benefit_deadline_alerts,
    broker_exists,
    broker_reference_counts,
    broker_reference_summary,
    create_broker,
    delete_broker,
    list_brokers,
    rename_broker,
    industry_breakdown,
    industry_colors,
    industry_shades,
    buy_linkage_applies,
    cancel_buy,
    cancel_sale,
    candidates_at_target,
    candidate_exists,
    create_buy,
    create_holding,
    create_sale,
    create_code_change_stock_event,
    create_other_acquisition_stock_event,
    create_stock_event,
    create_transfer_stock_event,
    delete_stock_event,
    list_stock_events,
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
from app.settings import (
    DEFAULT_BENEFIT_DEADLINE_ALERT_DAYS,
    DEFAULT_FETCH_START_TIME,
    FETCH_START_TIME_PATTERN,
    app_config,
    get_settings,
    prune_app_logs,
    settings_full_view,
    update_settings,
)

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


templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))
register_jinja_filters(templates.env)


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


# ---------------------------------------------------------------- pages
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    with db() as conn:
        st = get_settings(conn)
        config = app_config(conn)
        fetch_start_time = config["fetch_start_time"]
        confirm_dialogs_enabled = config["confirm_dialogs_enabled"]
        rows = conn.execute(
            """
            WITH latest AS (
              SELECT DISTINCT ON (code) code, price, captured_at
              FROM price_points ORDER BY code, captured_at DESC
            )
            SELECT h.id, h.code, h.account_type, h.broker, h.avg_price, h.shares,
                   s.name, s.market,
                   d.dividend_forecast, d.benefit_value, d.judgment_note,
                   l.price AS cur_price, l.captured_at AS price_at,
                   COALESCE(d.policy,
                     (SELECT policy FROM buy_lots b WHERE b.code = h.code
                      AND (b.account_type IS NULL OR b.account_type = h.account_type)
                      AND b.broker IS NOT DISTINCT FROM h.broker
                      ORDER BY (b.avg_price = h.avg_price AND b.shares = h.shares) DESC,
                               b.executed_date DESC NULLS LAST, b.id DESC LIMIT 1)) AS policy,
                   (SELECT executed_date FROM buy_lots b WHERE b.code = h.code
                    AND (b.account_type IS NULL OR b.account_type = h.account_type)
                    AND b.broker IS NOT DISTINCT FROM h.broker
                    ORDER BY (b.avg_price = h.avg_price AND b.shares = h.shares) DESC,
                             b.executed_date DESC NULLS LAST, b.id DESC LIMIT 1) AS purchase_date
            FROM holdings h
            JOIN stocks s ON s.code = h.code
            LEFT JOIN dividend_benefits d ON d.code = h.code
            LEFT JOIN latest l ON l.code = h.code
            ORDER BY h.code, h.account_type
            """
        ).fetchall()
        brokers = conn.execute(
            "SELECT name FROM brokers ORDER BY name"
        ).fetchall()

    items = []
    price_at = None
    for r in rows:
        price = fnum(r["cur_price"])
        avg = fnum(r["avg_price"])
        shares = r["shares"]
        div = fnum(r["dividend_forecast"]) or 0.0
        benefit = fnum(r["benefit_value"]) or 0.0
        value = price * shares if price is not None else None
        pnl = (price - avg) * shares if price is not None else None
        div_amt = div * shares
        item = dict(r)
        item.update(
            value=value,
            pnl=pnl,
            pnl_ratio=(price - avg) / avg if price is not None and avg else None,
            div_amt=div_amt,
            y_buy=div / avg if avg else None,
            y_now=div / price if price else None,
            yb_now=(div_amt + benefit) / (price * shares) if price else None,
        )
        items.append(item)
        if r["price_at"] and (price_at is None or r["price_at"] > price_at):
            price_at = r["price_at"]

    n = len(items)
    total_value = sum(i["value"] for i in items if i["value"] is not None)
    total_div = sum(i["div_amt"] for i in items)
    tax = st.get("tax_rate", 0.20315)
    monthly = total_div * (1 - tax) / 12
    avg_y_buy = sum(i["y_buy"] or 0 for i in items) / n if n else 0
    avg_y_now = sum(i["y_now"] or 0 for i in items) / n if n else 0
    kpi = dict(
        count=n,
        total_value=total_value,
        total_div=total_div,
        monthly=monthly,
        avg_y_buy=avg_y_buy,
        avg_y_now=avg_y_now,
        div_ratio=total_div / total_value if total_value else None,
        target_div=st.get("target_dividend_total"),
        target_monthly=st.get("target_monthly_income"),
        target_y_buy=st.get("target_yield_buy"),
        target_y_now=st.get("target_yield_now"),
        target_y_value=st.get("target_yield_portfolio", 0.04),
    )
    accounts = list(ACCOUNT_TYPES)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        dict(items=items, kpi=kpi, price_at=price_at, accounts=accounts,
             brokers=brokers,
             fetch_start_time=fetch_start_time, account_types=ACCOUNT_TYPES,
             confirm_dialogs_enabled=confirm_dialogs_enabled),
    )


def _script_json(value):
    """Serialize for embedding in a <script> block.

    Unlike the tojson filter (which escapes non-ASCII), this keeps
    Japanese labels readable, while escaping the characters that
    could break out of the tag -- the same set markupsafe escapes
    for tojson.
    """
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("'", "\\u0027")
    )


def _prev_trading_date(d, prev_snap_date):
    if prev_snap_date:
        return prev_snap_date
    # Fallback until two snapshot dates have accumulated: step back over
    # weekends only (exchange holidays are not accounted for).
    cur = d - timedelta(days=1)
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur


@app.get("/summary", response_class=HTMLResponse)
def summary(request: Request):
    with db() as conn:
        run = conn.execute(
            "SELECT * FROM fetch_runs WHERE finished_at IS NOT NULL"
            " AND note LIKE 'batch%' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if run is None:
            run = conn.execute(
                "SELECT * FROM fetch_runs WHERE finished_at IS NOT NULL"
                " ORDER BY id DESC LIMIT 1"
            ).fetchone()
        dates = conn.execute(
            "SELECT DISTINCT snap_date FROM daily_snapshots WHERE code <> 'N225'"
            " ORDER BY snap_date DESC LIMIT 2"
        ).fetchall()
        latest_date = dates[0]["snap_date"] if dates else None
        prev_date = dates[1]["snap_date"] if len(dates) > 1 else None
        snaps = {}
        if latest_date:
            for r in conn.execute(
                "SELECT * FROM daily_snapshots WHERE snap_date = %s", (latest_date,)
            ).fetchall():
                snaps[r["code"]] = r
        prev_snaps = {}
        if prev_date:
            for r in conn.execute(
                "SELECT * FROM daily_snapshots WHERE snap_date = %s", (prev_date,)
            ).fetchall():
                prev_snaps[r["code"]] = r
        names = {
            r["code"]: r["name"]
            for r in conn.execute("SELECT code, name FROM stocks").fetchall()
        }
        changes = []
        if run:
            for c in conn.execute(
                "SELECT * FROM dividend_changes WHERE run_id = %s ORDER BY code",
                (run["id"],),
            ).fetchall():
                snap = snaps.get(c["code"]) or {}
                prev_snap = prev_snaps.get(c["code"]) or {}
                new_yield = fnum(snap.get("dividend_yield"))
                if prev_snap.get("dividend_yield") is not None:
                    old_yield = fnum(prev_snap["dividend_yield"])
                elif snap.get("close_price") and c["old_div"] is not None:
                    # Only one snapshot date so far: express the old yield
                    # at the same (latest) price to isolate the dividend change.
                    old_yield = float(c["old_div"]) / float(snap["close_price"]) * 100
                else:
                    old_yield = None
                changes.append(
                    dict(
                        code=c["code"],
                        name=names.get(c["code"], ""),
                        old_div=fnum(c["old_div"]),
                        new_div=fnum(c["new_div"]),
                        old_yield=old_yield,
                        new_yield=new_yield,
                    )
                )
    # Nikkei 225: latest snapshot close = previous trading day,
    # its prev_close = the day before that.
    nikkei = None
    nsnap = snaps.get("N225")
    if nsnap and nsnap.get("close_price") and nsnap.get("prev_close"):
        close = float(nsnap["close_price"])
        prev_close = float(nsnap["prev_close"])
        nikkei = dict(
            date=latest_date,
            prev_date=_prev_trading_date(latest_date, prev_date),
            close=close,
            prev_close=prev_close,
            diff=close - prev_close,
            pct=(close - prev_close) / prev_close * 100,
        )
    # Top movers: latest close vs previous close (previous snapshot date
    # when available, otherwise the snapshot's own prev_close).
    # Held stocks only: purchase candidates share the snapshot table
    # but are not part of the portfolio summary.
    with db() as conn:
        holding_codes = {
            r["code"]
            for r in conn.execute("SELECT DISTINCT code FROM holdings").fetchall()
        }
        target_hits = [
            dict(code=r["code"], name=r["name"],
                 target_price=fnum(r["target_price"]),
                 close_price=fnum(r["close_price"]))
            for r in candidates_at_target(conn)
        ]
        deadline_alerts = benefit_deadline_alerts(
            conn, app_config(conn)["benefit_deadline_alert_days"]
        )
        industry_rows = industry_breakdown(conn)
        # Held codes with no fetched price are invisible on the
        # value-basis chart (they contribute 0); the template notes
        # how many such codes exist.
        priceless_count = conn.execute(
            "SELECT COUNT(DISTINCT h.code) AS n FROM holdings h"
            " WHERE NOT EXISTS (SELECT 1 FROM price_points p"
            "                   WHERE p.code = h.code)"
        ).fetchone()["n"]
    # Axis labels carry the industry name, its stock count and its
    # share of the total evaluation value as a percentage with one
    # decimal, so small bars stay readable without being
    # grouped into a catch-all category. Bars are ordered by
    # evaluation value descending; each bar is stacked from one
    # segment per held stock (largest first), colored with shades
    # of the industry's fixed color (see
    # services.industry_colors / industry_shades), so the segments
    # are embedded in bar order for the chart and its tooltips.
    total_value = sum(r["value"] for r in industry_rows)

    def _share(part, total):
        return f"{part / total * 100:.1f}" if total else "0.0"

    base_colors = industry_colors([r["industry"] for r in industry_rows])
    segments = []
    for row, base_color in zip(industry_rows, base_colors):
        shades = industry_shades(base_color, len(row["stocks"]))
        for stock, color in zip(row["stocks"], shades):
            segments.append(dict(
                industry=row["industry"],
                code=stock["code"],
                name=stock["name"],
                value=stock["value"],
                account_type=stock["account_type"],
                color=color,
            ))
    industry_chart = dict(
        total_value=total_value,
        # Total stock count for the heading: the sum of the
        # per-industry counts of industry_breakdown (each is a
        # holding-row count), i.e. the number of holding rows
        # (code x account type). Server-side value, like
        # total_value.
        total_count=sum(r["count"] for r in industry_rows),
        labels_json=_script_json([
            f"{r['industry']} {r['count']}銘柄"
            f" {_share(r['value'], total_value)}%"
            for r in industry_rows
        ]),
        segments_json=_script_json(segments),
        # The per-industry totals for the tooltip title: the
        # server-side "value" of industry_breakdown is the single
        # source, passed in label (bar) order alongside the labels.
        totals_json=_script_json([r["value"] for r in industry_rows]),
    )

    movers = []
    for code, s in snaps.items():
        if code == "N225" or code not in holding_codes:
            continue
        close = fnum(s.get("close_price"))
        if prev_date and code in prev_snaps:
            prev_price = fnum(prev_snaps[code].get("close_price"))
        else:
            prev_price = fnum(s.get("prev_close"))
        if close and prev_price:
            movers.append(
                dict(
                    code=code,
                    name=names.get(code, ""),
                    prev_price=prev_price,
                    price=close,
                    pct=(close - prev_price) / prev_price * 100,
                )
            )
    movers.sort(key=lambda m: abs(m["pct"]), reverse=True)
    counts = dict(
        up=sum(1 for m in movers if m["pct"] > 0),
        down=sum(1 for m in movers if m["pct"] < 0),
        flat=sum(1 for m in movers if m["pct"] == 0),
    )
    fetch_notice = None
    if run:
        reason = fetch_service.refusal_reason_from_note(run["note"])
        # 完了見込み超過の理由は締切日を含む文言のため、定数との
        # 完全一致ではなく種別で対処文言を出し分ける。
        remedy = None
        if reason == fetch_service.REASON_MARKET_OPEN:
            remedy = "市場が閉まった後（15:30以降）に手動で取得できます。"
        elif fetch_service.is_overrun_reason(reason):
            remedy = "設定で取得開始時刻を変更してください。"
        if reason is not None and remedy is not None:
            fetch_notice = dict(reason=reason, remedy=remedy)
    holiday_failed = fetch_service.holiday_refresh_failed(db=db)
    batch = None
    if run:
        mins = None
        if run["started_at"] and run["finished_at"]:
            mins = round(
                (run["finished_at"] - run["started_at"]).total_seconds() / 60
            )
        batch = dict(
            total=run["total_count"] or 0,
            done=run["done_count"] or 0,
            ok=run["ok_count"] or 0,
            ng=run["ng_count"] or 0,
            started=run["started_at"],
            finished=run["finished_at"],
            minutes=mins,
        )
    return templates.TemplateResponse(
        request,
        "summary.html",
        dict(
            updated_at=run["finished_at"] if run else None,
            batch=batch,
            changes=changes,
            nikkei=nikkei,
            movers=movers[:10],
            counts=counts,
            target_hits=target_hits,
            industry_chart=industry_chart,
            priceless_count=priceless_count,
            deadline_alerts=deadline_alerts,
            fetch_notice=fetch_notice,
            holiday_failed=holiday_failed,
            latest_date=latest_date,
            prev_date=_prev_trading_date(latest_date, prev_date) if latest_date else None,
        ),
    )


def _rows_with_derived_status(rows, order_shares_field):
    """Rows as plain dicts with the status derived from the ordered
    and executed share counts (see services.derive_trade_status)."""
    return [
        dict(r, status=derive_trade_status(
            r[order_shares_field], r["executed_shares"], r["status"]))
        for r in rows
    ]


@app.get("/history", response_class=HTMLResponse)
def history(request: Request):
    with db() as conn:
        buys = _rows_with_derived_status(
            conn.execute(
                "SELECT * FROM buy_lots ORDER BY executed_date DESC NULLS LAST, id DESC"
            ).fetchall(), "shares")
        sales = _rows_with_derived_status(
            conn.execute(
                "SELECT * FROM sales ORDER BY order_start_date DESC NULLS LAST, id DESC"
            ).fetchall(), "sell_shares")
        # Rows that can be corrected (spec 3.3): linked trades
        # (account type set, not cancelled) holding delta events;
        # a legacy-only trade counts through the simulated
        # conversion, as its preview does. The dialog's initial
        # values come from the same resolution: the primary
        # event's effective date / price and the trade's total
        # executed shares.
        def _with_correction(row, source_type, kind):
            defaults = correction_dialog_defaults(
                conn, source_type=source_type, source_id=row["id"],
                kind=kind, row=row)
            if defaults is None:
                return dict(row, can_correct=False, corr_date="",
                            corr_shares=row["executed_shares"] or 0,
                            corr_price="")
            price = defaults["price"]
            return dict(
                row, can_correct=True,
                corr_date=defaults["executed_date"] or "",
                corr_shares=defaults["executed_shares"],
                corr_price=price if price is not None else "")

        buys = [_with_correction(b, "buy_lot", "buy") for b in buys]
        sales = [_with_correction(s, "sale", "sell") for s in sales]
        brokers = conn.execute(
            "SELECT name FROM brokers ORDER BY name"
        ).fetchall()
        stock_events = list_stock_events(conn)
        confirm_dialogs_enabled = app_config(conn)["confirm_dialogs_enabled"]
    return templates.TemplateResponse(
        request, "history.html",
        dict(buys=buys, sales=sales, account_types=ACCOUNT_TYPES,
             brokers=brokers, stock_events=stock_events,
             confirm_dialogs_enabled=confirm_dialogs_enabled),
    )


# ------------------------------------------------------------ 保有イベント参照
# Issue #134: キー（銘柄×口座区分×証券会社）ごとのイベント列を導出の
# 処理順に表示する参照専用画面。種別・発生源の表示名は dashboard.html
# の KIND_LABEL／SOURCE_LABEL と同じ値を使う。
_KIND_LABEL = {
    "buy": "買い連動", "sell": "売り連動", "cancel": "取消",
    "delete": "削除", "add": "手動追加", "import": "インポート",
    "baseline": "保有状態", "correction": "訂正",
    "baseline_correction": "保有状態の訂正", "ratio": "分割・併合",
    "transfer": "移管・移動", "other_acquisition": "その他の取得",
}
_SOURCE_LABEL = {
    "buy_lot": "買い履歴", "sale": "売り履歴", "manual": "手動",
    "import": "インポート", "transfer": "株式イベント",
    "reprice": "株式イベント", "code_change": "株式イベント",
}


def _kind_label(event):
    if event.get("kind") == "transfer":
        if event.get("source_type") == "reprice":
            return "単価付け替え"
        if event.get("source_type") == "code_change":
            return "銘柄変更"
    return _KIND_LABEL.get(event.get("kind"), event.get("kind") or "")


def _event_content(event):
    kind = event.get("kind")
    if kind == "ratio":
        if event.get("ratio") is not None:
            return f"×{fmt_price(event['ratio'])}"
        if event.get("ratio_from") is not None and event.get("ratio_to") is not None:
            return f"{event['ratio_from']} → {event['ratio_to']}"
        return "―"
    parts = []
    if event.get("abs_shares") is not None:
        parts.append(f"{event['abs_shares']:,}株")
    if event.get("abs_avg_price") is not None:
        parts.append(f"平均取得単価 {fmt_price(event['abs_avg_price'])}円")
    if event.get("delta_shares") is not None:
        parts.append(f"{event['delta_shares']:+,}株")
    if event.get("price") is not None:
        parts.append(f"単価 {fmt_price(event['price'])}円")
    return "、".join(parts) if parts else "―"


@app.get("/holding-events", response_class=HTMLResponse)
def holding_events_page(request: Request):
    code = request.query_params.get("code")
    account_type = request.query_params.get("account_type")
    broker = request.query_params.get("broker") or None
    selected = bool(code) and account_type in ACCOUNT_TYPES
    with db() as conn:
        key_rows = conn.execute(
            "SELECT DISTINCT e.code, e.account_type, e.broker, s.name"
            " FROM holding_events e"
            " LEFT JOIN stocks s ON s.code = e.code"
            " ORDER BY e.code, e.account_type, e.broker"
        ).fetchall()
        rows = []
        if selected:
            events = [
                dict(r)
                for r in list_holding_events(conn, code, account_type, broker)
            ]
            rows = [
                dict(
                    trace_row,
                    kind_label=_kind_label(trace_row["event"]),
                    source_label=_SOURCE_LABEL.get(
                        trace_row["event"].get("source_type"),
                        trace_row["event"].get("source_type") or "",
                    ),
                    content=_event_content(trace_row["event"]),
                )
                for trace_row in derive_trace(events)
            ]
    codes = []
    seen_codes = set()
    brokers = []
    seen_brokers = set()
    for r in key_rows:
        if r["code"] not in seen_codes:
            seen_codes.add(r["code"])
            codes.append(dict(code=r["code"], name=r["name"]))
        if r["broker"] and r["broker"] not in seen_brokers:
            seen_brokers.add(r["broker"])
            brokers.append(r["broker"])
    return templates.TemplateResponse(
        request, "holding_events.html",
        dict(rows=rows, codes=codes, brokers=brokers,
             account_types=ACCOUNT_TYPES, selected=selected,
             selected_code=code or "", selected_account_type=account_type,
             selected_broker=broker),
    )


@app.get("/master", response_class=HTMLResponse)
def master(request: Request):
    with db() as conn:
        rows = conn.execute(
            """
            SELECT d.*, s.name FROM dividend_benefits d
            LEFT JOIN stocks s ON s.code = d.code ORDER BY d.code
            """
        ).fetchall()
    editor = {
        r["code"]: dict(
            benefit_value=fnum(r["benefit_value"]),
            benefit_desc=r["benefit_desc"],
            judgment_on=_date_out(r["judgment_on"]),
            judgment_note=r["judgment_note"],
            funding_target=bool(r["funding_target"]),
            policy=r["policy"],
        )
        for r in rows
    }
    return templates.TemplateResponse(
        request, "master.html", dict(rows=rows, editor=editor)
    )


@app.get("/benefit-memos", response_class=HTMLResponse)
def benefit_memos_page(request: Request):
    with db() as conn:
        rows = [_benefit_memo_out(r) for r in list_benefit_memo_rows(conn)]
        deadline_alerts = benefit_deadline_alerts(
            conn, app_config(conn)["benefit_deadline_alert_days"]
        )
    editor = {
        r["code"]: {field: r[field] for field in BENEFIT_MEMO_FIELDS}
        for r in rows
    }
    return templates.TemplateResponse(
        request, "benefit_memos.html",
        dict(rows=rows, editor=editor, deadline_alerts=deadline_alerts),
    )


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    with db() as conn:
        view = settings_full_view(conn)
        view["brokers"] = list_brokers(conn)
    return templates.TemplateResponse(request, "settings.html", view)


# ---------------------------------------------------------------- JSON API
# /api/v1 is the single interface for trades, the dividend/benefit
# master and the settings: the web UI uses it, and future external
# integrations use the same paths and shapes. Writes go through the
# service layer above, so derivations and log events are identical
# no matter which client calls.


def _date_out(v):
    return v.isoformat() if v is not None else None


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


def _validate_account_type(v):
    """口座区分は許可リスト（ACCOUNT_TYPES）の値だけを受け付ける。

    None（口座区分なし＝保有に連動しない）はそのまま通す。
    """
    if v is not None and v not in ACCOUNT_TYPES:
        raise ValueError(
            "口座は" + "・".join(ACCOUNT_TYPES)
            + "のいずれかを指定してください"
        )
    return v


class BuyIn(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1)]
    name: str | None = None
    avg_price: float | None = Field(default=None, ge=0)
    shares: int | None = Field(default=None, ge=0)
    purchase_date: date | None = None
    policy: str | None = None
    trigger_note: str | None = None
    note: str | None = None
    status: str | None = None
    account_type: str | None = None
    order_start_date: date | None = None
    executed_date: date | None = None
    executed_shares: int | None = Field(default=None, ge=0)
    broker: str | None = None
    baseline_included: bool | None = None

    @field_validator("account_type")
    @classmethod
    def _account_type_allowed(cls, v):
        return _validate_account_type(v)


class SaleIn(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1)]
    name: str | None = None
    buy_price: float | None = Field(default=None, ge=0)
    sell_price: float | None = Field(default=None, ge=0)
    sell_shares: int | None = Field(default=None, ge=0)
    executed_shares: int | None = Field(default=None, ge=0)
    order_start_date: date | None = None
    executed_date: date | None = None
    profit: float | None = None
    status: str | None = None
    memo: str | None = None
    account_type: str | None = None
    broker: str | None = None
    baseline_included: bool | None = None

    @field_validator("account_type")
    @classmethod
    def _account_type_allowed(cls, v):
        return _validate_account_type(v)


class StockEventIn(BaseModel):
    kind: str
    code: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1)]
    account_type: str | None = None
    broker: str | None = None
    event_date: date
    ratio_from: int | None = Field(default=None, gt=0)
    ratio_to: int | None = Field(default=None, gt=0)
    fraction_price: float | None = Field(default=None, ge=0)
    # 133b: transfer / reprice pair fields.
    from_account_type: str | None = None
    from_broker: str | None = None
    to_account_type: str | None = None
    to_broker: str | None = None
    shares: int | None = Field(default=None, gt=0)
    # 133c: other acquisition field (the inherited per-share price).
    price: float | None = Field(default=None, ge=0)
    # 133b: code change fields.
    new_code: str | None = None
    allocated_shares: int | None = Field(default=None, gt=0)

    @field_validator("account_type", "from_account_type",
                     "to_account_type")
    @classmethod
    def _account_type_allowed(cls, v):
        return _validate_account_type(v)


class ExecutionIn(BaseModel):
    executed_date: date
    executed_shares: int = Field(gt=0)
    price: float = Field(ge=0)
    baseline_included: bool | None = None


class CorrectionIn(BaseModel):
    executed_date: date
    executed_shares: int = Field(ge=0)
    price: float = Field(ge=0)

class BaselineCorrectionIn(BaseModel):
    event_date: date
    abs_shares: int = Field(ge=0)
    abs_avg_price: float = Field(ge=0)


class TradeDeletePreviewOut(BaseModel):
    shares_before: int
    shares_after: int
    avg_before: float | None
    avg_after: float | None


class CorrectionPreviewOut(TradeDeletePreviewOut):
    crosses_baseline_on: date | None


class BenefitIn(BaseModel):
    benefit_value: float | None = Field(default=None, ge=0)
    benefit_desc: str | None = None
    judgment_on: date | None = None
    judgment_note: str | None = None
    funding_target: bool | None = None
    policy: str | None = None


class SettingsIn(BaseModel):
    tax_rate_pct: float = Field(ge=0, le=100)
    target_dividend_total: float = Field(ge=0)
    target_yield_buy_pct: float = Field(ge=0)
    target_yield_now_pct: float = Field(ge=0)
    target_yield_portfolio_pct: float = Field(ge=0)
    log_retention_days: int = Field(default=90, ge=1, le=3650)
    otel_enabled: bool = False
    otel_endpoint: str | None = None
    swagger_enabled: bool = False
    confirm_dialogs_enabled: bool = True
    fetch_start_time: str = Field(
        default=DEFAULT_FETCH_START_TIME, pattern=FETCH_START_TIME_PATTERN
    )
    benefit_deadline_alert_days: int = Field(
        default=DEFAULT_BENEFIT_DEADLINE_ALERT_DAYS, ge=0, le=3650
    )


class BuyOut(BaseModel):
    id: int
    code: str | None
    name: str | None
    avg_price: float | None
    shares: int | None
    purchase_date: date | None
    policy: str | None
    trigger_note: str | None
    note: str | None
    status: str
    account_type: str | None
    cancelled_at: datetime | None
    order_start_date: date | None
    executed_date: date | None
    executed_shares: int | None
    broker: str | None


class SaleOut(BaseModel):
    id: int
    code: str | None
    name: str | None
    buy_price: float | None
    sell_price: float | None
    sell_shares: int | None
    executed_shares: int | None
    order_start_date: date | None
    executed_date: date | None
    profit: float | None
    status: str
    memo: str | None
    account_type: str | None
    cancelled_at: datetime | None
    broker: str | None


class BenefitOut(BaseModel):
    code: str
    name: str | None
    dividend_forecast: float | None
    dividend_auto: float | None
    benefit_value: float | None
    benefit_desc: str | None
    funding_target: bool | None
    judgment_on: date | None
    judgment_note: str | None
    policy: str | None
    created_on: date | None


class SettingsOut(BaseModel):
    tax_rate_pct: float
    target_dividend_total: float
    target_monthly_income: int
    target_yield_buy_pct: float
    target_yield_now_pct: float
    target_yield_portfolio_pct: float
    log_retention_days: int
    otel_enabled: bool
    otel_endpoint: str
    swagger_enabled: bool
    confirm_dialogs_enabled: bool
    fetch_start_time: str
    benefit_deadline_alert_days: int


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


class HoldingIn(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1)]
    account_type: Annotated[str, StringConstraints(strip_whitespace=True,
                                                   min_length=1)]
    avg_price: float = Field(ge=0)
    shares: int = Field(ge=0)

    @field_validator("account_type")
    @classmethod
    def _account_type_allowed(cls, v):
        return _validate_account_type(v)


class HoldingOut(BaseModel):
    id: int
    code: str
    name: str | None
    account_type: str
    avg_price: float | None
    shares: int
    broker: str | None


class HoldingEventOut(BaseModel):
    id: int
    code: str
    account_type: str
    kind: str
    source_type: str
    source_id: int | None
    # New-model events (baselines and other non-delta kinds) carry
    # no delta or before/after state, so these three are nullable.
    delta_shares: int | None
    shares_before: int | None
    shares_after: int | None
    avg_price_before: float | None
    avg_price_after: float | None
    reverses_event_id: int | None
    created_at: datetime
    broker: str | None
    event_date: date | None
    abs_shares: int | None
    abs_avg_price: float | None
    price: float | None
    corrects_event_id: int | None
    voided_at: datetime | None
    not_in_baseline: bool
    ratio: float | None
    event_group_id: str | None


class HoldingImportFailureOut(BaseModel):
    row: int
    reason: str


class HoldingImportDiscrepancyOut(BaseModel):
    code: str
    account_type: str
    before_shares: int
    csv_shares: int


class HoldingImportOut(BaseModel):
    baselines: int
    failed: int
    failures: list[HoldingImportFailureOut]
    discrepancies: list[HoldingImportDiscrepancyOut]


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


class HoldingAlignIn(BaseModel):
    shares: int = Field(ge=0)
    avg_price: float | None = Field(default=None, ge=0)

    @field_validator("avg_price")
    @classmethod
    def _avg_price_required_for_positive_shares(cls, v, info):
        if v is None and (info.data.get("shares") or 0) > 0:
            raise ValueError(
                "株数が0より大きい場合は平均取得単価を指定してください"
            )
        return v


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


def _benefit_memo_out(r):
    return dict(
        code=r["code"], name=r.get("name"),
        shareholder_no=r["shareholder_no"],
        deadline_1=_date_out(r["deadline_1"]),
        deadline_2=_date_out(r["deadline_2"]),
        delivery_waiting=bool(r["delivery_waiting"]),
        status=r["status"],
        form_arrival_1=_date_out(r["form_arrival_1"]),
        form_arrival_2=_date_out(r["form_arrival_2"]),
        item_arrival_1=_date_out(r["item_arrival_1"]),
        item_arrival_2=_date_out(r["item_arrival_2"]),
    )


class BenefitMemoIn(BaseModel):
    shareholder_no: str | None = None
    deadline_1: date | None = None
    deadline_2: date | None = None
    delivery_waiting: bool | None = None
    status: str | None = None
    form_arrival_1: date | None = None
    form_arrival_2: date | None = None
    item_arrival_1: date | None = None
    item_arrival_2: date | None = None


class BenefitMemoOut(BaseModel):
    code: str
    name: str | None
    shareholder_no: str | None
    deadline_1: date | None
    deadline_2: date | None
    delivery_waiting: bool
    status: str | None
    form_arrival_1: date | None
    form_arrival_2: date | None
    item_arrival_1: date | None
    item_arrival_2: date | None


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


def _candidate_out(r):
    close = fnum(r["close_price"])
    prev = fnum(r["prev_close"])
    change = change_pct = None
    if close is not None and prev:
        change = close - prev
        change_pct = change / prev * 100
    target = fnum(r["target_price"])
    return dict(
        code=r["code"], name=r["name"],
        added_at=r["added_at"].isoformat() if r["added_at"] else None,
        snap_date=_date_out(r["snap_date"]),
        close_price=close, prev_close=prev,
        change=change, change_pct=change_pct,
        dividend_forecast=fnum(r["dividend_forecast"]),
        dividend_yield=fnum(r["dividend_yield"]),
        per=fnum(r["per"]), pbr=fnum(r["pbr"]),
        policy=r["policy"], memo=r["memo"], target_price=target,
        reached=(target is not None and close is not None
                 and close <= target),
    )


class CandidateIn(BaseModel):
    code: str = Field(min_length=4, max_length=5, pattern=r"^[0-9A-Za-z]+$")


class CandidateOut(BaseModel):
    code: str
    name: str | None
    price_is_prev_close: bool = False
    added_at: str | None
    snap_date: date | None
    close_price: float | None
    prev_close: float | None
    change: float | None
    change_pct: float | None
    dividend_forecast: float | None
    dividend_yield: float | None
    per: float | None
    pbr: float | None
    policy: str | None
    memo: str | None
    target_price: float | None
    reached: bool


class CandidateUpdateIn(BaseModel):
    policy: str | None = None
    memo: str | None = None
    target_price: float | None = Field(default=None, ge=0)


@app.get("/candidates", response_class=HTMLResponse)
def candidates_page(request: Request):
    with db() as conn:
        rows = [_candidate_out(r) for r in list_candidate_rows(conn)]
        confirm_dialogs_enabled = app_config(conn)["confirm_dialogs_enabled"]
    editor = {
        r["code"]: dict(policy=r["policy"], memo=r["memo"],
                        target_price=r["target_price"])
        for r in rows
    }
    return templates.TemplateResponse(
        request, "candidates.html",
        dict(rows=rows, editor=editor,
             confirm_dialogs_enabled=confirm_dialogs_enabled),
    )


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


class CandidatePreviewOut(BaseModel):
    code: str
    name: str | None
    close_price: float | None
    price_is_prev_close: bool = False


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


class BrokerIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                             min_length=1, max_length=100)]


class BrokerOut(BaseModel):
    name: str
    holdings: int
    buy_lots: int
    sales: int
    holding_events: int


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
