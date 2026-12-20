"""サマリー画面（/summary）。"""
import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import trading_calendar
from app.core.ai_ir_check import latest_ir_check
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
from app.settings import app_config
from app.templating import templates

router = APIRouter()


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
            "SELECT dc.code, dc.old_div, dc.new_div, s.name,"
            " p.price AS close_price"
            " FROM dividend_changes dc"
            " LEFT JOIN stocks s ON s.code = dc.code"
            " LEFT JOIN current_prices p ON p.code = dc.code"
            " WHERE dc.run_id = %s ORDER BY dc.code",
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
        " WHERE NOT EXISTS (SELECT 1 FROM current_prices p"
        "                   WHERE p.code = h.code)"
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
        "SELECT h.code, s.name, cp.price AS close_price,"
        " latest.prev_close"
        " FROM (SELECT DISTINCT code FROM holdings) h"
        " LEFT JOIN stocks s ON s.code = h.code"
        " LEFT JOIN current_prices cp ON cp.code = h.code"
        " LEFT JOIN LATERAL ("
        "   SELECT prev_close FROM daily_snapshots"
        "   WHERE code = h.code ORDER BY snap_date DESC LIMIT 1"
        " ) latest ON true"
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


def _batch_summary(run):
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
    return batch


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
        quotation_imports = quotation_store.latest_imports(conn)
    industry_chart = _industry_chart(industry_rows)
    counts = _mover_counts(movers)
    holiday_failed = trading_calendar.holiday_refresh_failed(db=db)
    batch = _batch_summary(run)
    return templates.TemplateResponse(
        request,
        "summary.html",
        dict(
            batch=batch,
            changes=changes,
            movers=movers[:10],
            counts=counts,
            target_hits=target_hits,
            industry_chart=industry_chart,
            priceless_count=priceless_count,
            deadline_alerts=deadline_alerts,
            holiday_failed=holiday_failed,
            ir_check=ir_check,
            quotation_imports=quotation_imports,
        ),
    )
