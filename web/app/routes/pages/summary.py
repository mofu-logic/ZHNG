"""サマリー画面（/summary）。"""
import json
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import fetch_service, trading_calendar
from app.core.ai_ir_check import latest_ir_check
from app.config import JST
from app.db import db
from app.formatting import fnum
from app.quotations import store as quotation_store
from app.routes.pages.common import _prev_trading_date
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


def _snapshot_dates(conn):
    dates = conn.execute(
        "SELECT DISTINCT snap_date FROM daily_snapshots WHERE code <> 'N225'"
        " ORDER BY snap_date DESC LIMIT 2"
    ).fetchall()
    latest_date = dates[0]["snap_date"] if dates else None
    prev_date = dates[1]["snap_date"] if len(dates) > 1 else None
    return latest_date, prev_date


def _snapshots_by_code(conn, snap_date):
    snaps = {}
    if snap_date:
        for r in conn.execute(
            "SELECT * FROM daily_snapshots WHERE snap_date = %s", (snap_date,)
        ).fetchall():
            snaps[r["code"]] = r
    return snaps


def _stock_names(conn):
    return {
        r["code"]: r["name"]
        for r in conn.execute("SELECT code, name FROM stocks").fetchall()
    }


def _dividend_changes(conn, run, snaps, prev_snaps, names):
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
    return changes


def _nikkei_summary(snaps, latest_date, prev_date):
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
    return nikkei


def _holding_codes(conn):
    return {
        r["code"]
        for r in conn.execute("SELECT DISTINCT code FROM holdings").fetchall()
    }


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
        " WHERE NOT EXISTS (SELECT 1 FROM price_points p"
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


def _top_movers(snaps, prev_snaps, prev_date, holding_codes, names):
    # Top movers: latest close vs previous close (previous snapshot
    # date when available, otherwise the snapshot's own prev_close).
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
    return movers


def _mover_counts(movers):
    return dict(
        up=sum(1 for m in movers if m["pct"] > 0),
        down=sum(1 for m in movers if m["pct"] < 0),
        flat=sum(1 for m in movers if m["pct"] == 0),
    )


def _fetch_notice(run):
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
    return fetch_notice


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
        latest_date, prev_date = _snapshot_dates(conn)
        snaps = _snapshots_by_code(conn, latest_date)
        prev_snaps = _snapshots_by_code(conn, prev_date)
        names = _stock_names(conn)
        changes = _dividend_changes(conn, run, snaps, prev_snaps, names)
    nikkei = _nikkei_summary(snaps, latest_date, prev_date)
    nikkei_holiday = None
    if nikkei:
        today = datetime.now(JST).date()
        with db() as conn:
            is_trading = trading_calendar.is_trading_day(conn, today)
        if not is_trading:
            nikkei_holiday = dict(today=today, snapshot_date=nikkei["date"])
    # Top movers are held stocks only: purchase candidates share
    # the snapshot table but are not part of the portfolio summary.
    with db() as conn:
        holding_codes = _holding_codes(conn)
        target_hits = _target_hits(conn)
        deadline_alerts = benefit_deadline_alerts(
            conn, app_config(conn)["benefit_deadline_alert_days"]
        )
        industry_rows = industry_breakdown(conn)
        priceless_count = _priceless_count(conn)
        ir_check = latest_ir_check(conn)
        quotation_imports = quotation_store.latest_imports(conn)
    industry_chart = _industry_chart(industry_rows)
    movers = _top_movers(snaps, prev_snaps, prev_date, holding_codes, names)
    counts = _mover_counts(movers)
    fetch_notice = _fetch_notice(run)
    holiday_failed = trading_calendar.holiday_refresh_failed(db=db)
    batch = _batch_summary(run)
    return templates.TemplateResponse(
        request,
        "summary.html",
        dict(
            batch=batch,
            changes=changes,
            nikkei=nikkei,
            nikkei_holiday=nikkei_holiday,
            movers=movers[:10],
            counts=counts,
            target_hits=target_hits,
            industry_chart=industry_chart,
            priceless_count=priceless_count,
            deadline_alerts=deadline_alerts,
            fetch_notice=fetch_notice,
            holiday_failed=holiday_failed,
            ir_check=ir_check,
            quotation_imports=quotation_imports,
            latest_date=latest_date,
            prev_date=_prev_trading_date(latest_date, prev_date) if latest_date else None,
        ),
    )
