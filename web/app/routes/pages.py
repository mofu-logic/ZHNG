"""画面系ルート（HTML ページ）。

main.py から分割した画面ハンドラと、画面だけが使うヘルパーを
APIRouter としてここに置く（#78 単位2a）。main.py 側の基盤系
（fetch_all 等）には依存しない。

_date_out / _benefit_memo_out / _candidate_out は画面と /api/v1 の
双方が使う行シリアライザで、もとは main.py にあった。画面と一緒に
ここへ移し、main.py の API ハンドラはここから import して使う
（このモジュールから main.py を import する方向は作らない）。
"""
import json
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import fetch_service
from app.config import ACCOUNT_TYPES
from app.db import db
from app.derivation import derive_trace
from app.formatting import fnum, fmt_price
from app.services import (
    BENEFIT_MEMO_FIELDS,
    benefit_deadline_alerts,
    candidates_at_target,
    correction_dialog_defaults,
    derive_trade_status,
    industry_breakdown,
    industry_colors,
    industry_shades,
    list_benefit_memo_rows,
    list_brokers,
    list_candidate_rows,
    list_holding_events,
    list_stock_events,
)
from app.settings import app_config, get_settings, settings_full_view
from app.templating import templates

router = APIRouter()


def _date_out(v):
    return v.isoformat() if v is not None else None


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


# ---------------------------------------------------------------- pages
@router.get("/", response_class=HTMLResponse)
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


@router.get("/summary", response_class=HTMLResponse)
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


@router.get("/history", response_class=HTMLResponse)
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


@router.get("/holding-events", response_class=HTMLResponse)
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


@router.get("/master", response_class=HTMLResponse)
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


@router.get("/benefit-memos", response_class=HTMLResponse)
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


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    with db() as conn:
        view = settings_full_view(conn)
        view["brokers"] = list_brokers(conn)
    return templates.TemplateResponse(request, "settings.html", view)


@router.get("/candidates", response_class=HTMLResponse)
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
