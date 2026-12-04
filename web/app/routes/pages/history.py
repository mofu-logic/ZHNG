"""売買履歴画面（/history）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import ACCOUNT_TYPES
from app.db import db
from app.services import (
    correction_dialog_defaults,
    derive_trade_status,
    list_stock_events,
)
from app.settings import app_config
from app.templating import templates

router = APIRouter()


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
        benefit_statuses = {
            r["code"]: r["benefit_status"]
            for r in conn.execute(
                "SELECT code, benefit_status FROM benefits"
            ).fetchall()
        }
        stock_events = list_stock_events(conn)
        confirm_dialogs_enabled = app_config(conn)["confirm_dialogs_enabled"]
    return templates.TemplateResponse(
        request, "history.html",
        dict(buys=buys, sales=sales, account_types=ACCOUNT_TYPES,
             brokers=brokers, stock_events=stock_events,
             benefit_statuses=benefit_statuses,
             confirm_dialogs_enabled=confirm_dialogs_enabled),
    )
