"""サマリー画面（/summary）。"""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import trading_calendar
from app.core.ai_ir_check import (
    ir_check_connection_options,
    latest_ir_check,
)
from app.core.asset_history import (
    COOKIE_NAME,
    DEFAULT_PERIOD,
    PERIODS,
    load_asset_history,
    resolve_period,
)
from app.core.current_prices import prices_join_sql
from app.core.investment_trusts import list_investment_trusts
from app.core.kpi_cards import build_cards, load_config
from app.core.stock_list import load_holding_items
from app.core.yield_change import dividend_yield_pct, price_change
from app.db import db
from app.formatting import fnum
from app.quotations import store as quotation_store
from app.services import (
    benefit_deadline_alerts,
    candidates_at_target,
    industry_breakdown,
    industry_colors,
    industry_shades,
)
from app.settings import app_config, get_settings
from app.templating import templates

router = APIRouter()


def _latest_fetch_run(conn):
    run = conn.execute(
        "SELECT * FROM fetch_runs WHERE finished_at IS NOT NULL"
        " AND note LIKE 'batch%' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if run is None:
        run = conn.execute(
            "SELECT * FROM fetch_runs WHERE finished_at IS NOT NULL"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return run


def _dividend_changes(conn, run):
    """直近バッチの配当変化。利回りは変化前後の配当を、その銘柄の
    現在値（current_prices＝終値のある直近行）で割って求める。
    全銘柄共通の最新日付の行は見ないため、市場ごとに取り込み日が
    ずれていても対象銘柄が落ちない（Issue #586）。保存された
    利回りには依存しない。
    """
    changes = []
    if run:
        for c in conn.execute(
            ("SELECT dc.code, dc.old_div, dc.new_div, s.name,"
             " p.price AS close_price"
             " FROM dividend_changes dc"
             " LEFT JOIN stocks s ON s.code = dc.code")
            + prices_join_sql("dc.code", "p")
            + " WHERE dc.run_id = %s ORDER BY dc.code",
            (run["id"],),
        ).fetchall():
            close = fnum(c["close_price"])
            old_div = fnum(c["old_div"])
            new_div = fnum(c["new_div"])
            changes.append(
                dict(
                    code=c["code"],
                    name=c["name"] or "",
                    old_div=old_div,
                    new_div=new_div,
                    old_yield=dividend_yield_pct(old_div, close),
                    new_yield=dividend_yield_pct(new_div, close),
                )
            )
    return changes


def _target_hits(conn):
    return [
        dict(code=r["code"], name=r["name"],
             priority=r.get("priority"),
             target_price=fnum(r["target_price"]),
             close_price=fnum(r["close_price"]))
        for r in candidates_at_target(conn)
    ]


def _priceless_count(conn):
    # Held codes with no fetched price are invisible on the
    # value-basis chart (they contribute 0); the template notes
    # how many such codes exist.
    return conn.execute(
        "SELECT COUNT(DISTINCT h.code) AS n FROM holdings h"
        + prices_join_sql("h.code", "p")
        + " WHERE p.code IS NULL"
    ).fetchone()["n"]


def _industry_chart(industry_rows):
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
    return dict(
        total_value=total_value,
        # Total stock count for the heading: the sum of the
        # per-industry counts of industry_breakdown (each is a
        # holding-row count), i.e. the number of holding rows
        # (code x account type). Server-side value, like
        # total_value.
        total_count=sum(r["count"] for r in industry_rows),
        # The chart data is embedded by the template with the
        # standard tojson filter (Issue #803).
        labels=[
            f"{r['industry']} {r['count']}銘柄"
            f" {_share(r['value'], total_value)}%"
            for r in industry_rows
        ],
        segments=segments,
        # The per-industry totals for the tooltip title: the
        # server-side "value" of industry_breakdown is the single
        # source, passed in label (bar) order alongside the labels.
        totals=[r["value"] for r in industry_rows],
    )


def _top_movers(conn):
    """保有銘柄の値動き（騰落率の大きい順）。

    前日比は現在値（current_prices＝終値のある直近行）と、その
    銘柄の最新スナップショット行の prev_close で計算する
    （Issue #586）。全銘柄共通の最新2日付の比較はしないため、
    市場ごとに取り込み日がずれていても保有銘柄が落ちない。
    最新行に終値が無い日（売買なし）も、現在値と最新行の
    prev_close で比べる。prev_close が無い銘柄は値動きに入れず、
    前日行の終値で代用しない。購入候補は含めない。
    """
    movers = []
    for r in conn.execute(
        ("SELECT h.code, s.name, cp.price AS close_price,"
         " latest.prev_close"
         " FROM (SELECT DISTINCT code FROM holdings) h"
         " LEFT JOIN stocks s ON s.code = h.code")
        + prices_join_sql("h.code", "cp")
        + (" LEFT JOIN LATERAL ("
           "   SELECT prev_close FROM daily_snapshots"
           "   WHERE code = h.code ORDER BY snap_date DESC LIMIT 1"
           " ) latest ON true")
    ).fetchall():
        close = fnum(r["close_price"])
        prev_price = fnum(r["prev_close"])
        _change, pct = price_change(close, prev_price)
        if pct is not None:
            movers.append(
                dict(
                    code=r["code"],
                    name=r["name"] or "",
                    prev_price=prev_price,
                    price=close,
                    pct=pct,
                )
            )
    movers.sort(key=lambda m: (-abs(m["pct"]), m["code"]))
    return movers


def _mover_counts(movers):
    return dict(
        up=sum(1 for m in movers if m["pct"] > 0),
        down=sum(1 for m in movers if m["pct"] < 0),
        flat=sum(1 for m in movers if m["pct"] == 0),
    )


def _batch_failure_count(run):
    """冒頭の注意文に出す夜間バッチの失敗件数（Issue #635）。

    直近の完了済み実行が夜間バッチ（note が batch で始まる）で
    失敗があるときだけ件数を返し、それ以外（成功・未実行・
    手動取得）は 0 を返して注意文を出さない。配当予想の変化が
    使う直近実行の参照（_latest_fetch_run）は従来どおり残す。
    """
    if run and (run["note"] or "").startswith("batch"):
        return run["ng_count"] or 0
    return 0


@router.get("/api/v1/summary/asset-history")
def asset_history_api(period: str = DEFAULT_PERIOD):
    """資産の推移グラフの期間切り替え（サーバ側で絞り込む、ADR 008）。"""
    if period not in {key for key, _label, _months in PERIODS}:
        raise HTTPException(
            status_code=400,
            detail="期間の指定が不正です。期間タブから選び直してください。")
    with db() as conn:
        return JSONResponse(load_asset_history(conn, period))


@router.get("/summary", response_class=HTMLResponse)
def summary(request: Request):
    with db() as conn:
        run = _latest_fetch_run(conn)
        changes = _dividend_changes(conn, run)
    with db() as conn:
        movers = _top_movers(conn)
        target_hits = _target_hits(conn)
        deadline_alerts = benefit_deadline_alerts(
            conn, app_config(conn)["benefit_deadline_alert_days"]
        )
        industry_rows = industry_breakdown(conn)
        priceless_count = _priceless_count(conn)
        ir_check = latest_ir_check(conn)
        ir_connections = ir_check_connection_options(conn)
        quotation_imports = quotation_store.latest_imports(conn)
        asset_period = resolve_period(
            request.query_params.get("period"),
            request.cookies.get(COOKIE_NAME))
        asset_history = load_asset_history(conn, asset_period)
        # KPIカードは最上段に出す（Issue #1021）。全保有が対象で、
        # 値と補足の組み立ては core.kpi_cards が正（設定画面と共通）。
        kpi_config = load_config(conn)
        all_items, _price_at = load_holding_items(conn, {}, "", "")
        kpi_cards, kpi_notes = build_cards(
            all_items, list_investment_trusts(conn),
            get_settings(conn), kpi_config)
    industry_chart = _industry_chart(industry_rows)
    counts = _mover_counts(movers)
    holiday_failed = trading_calendar.holiday_refresh_failed(db=db)
    batch_ng = _batch_failure_count(run)
    return templates.TemplateResponse(
        request,
        "summary.html",
        dict(
            batch_ng=batch_ng,
            changes=changes,
            movers=movers[:10],
            counts=counts,
            target_hits=target_hits,
            industry_chart=industry_chart,
            priceless_count=priceless_count,
            deadline_alerts=deadline_alerts,
            holiday_failed=holiday_failed,
            ir_check=ir_check,
            ir_connections=ir_connections,
            quotation_imports=quotation_imports,
            asset_history=asset_history,
            asset_periods=PERIODS,
            kpi_cards=[c for c in kpi_cards if c["visible"]],
            kpi_columns=kpi_config["columns"],
            kpi_notes=kpi_notes,
        ),
    )
