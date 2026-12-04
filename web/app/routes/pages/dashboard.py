"""ダッシュボード画面（/）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import ACCOUNT_TYPES
from app.db import db
from app.formatting import fnum
from app.settings import app_config, get_settings, settings_view
from app.templating import templates

router = APIRouter()


def _average_and_excluded(values):
    """None（計算できない値）を除いた平均と、除外件数を返す。"""
    values = list(values)
    vals = [v for v in values if v is not None]
    avg = sum(vals) / len(vals) if vals else None
    return avg, len(values) - len(vals)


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
                   d.dividend_forecast, bn.benefit_value, bn.benefit_status,
                   j.judgment_on, j.judgment_note, j.funding_target,
                   j.policy AS judgment_policy,
                   l.price AS cur_price, l.captured_at AS price_at,
                   COALESCE(j.policy,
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
            LEFT JOIN benefits bn ON bn.code = h.code
            LEFT JOIN stock_judgments j ON j.code = h.code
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
    avg_y_buy, avg_y_buy_excluded = _average_and_excluded(
        i["y_buy"] for i in items)
    avg_y_now, avg_y_now_excluded = _average_and_excluded(
        i["y_now"] for i in items)
    kpi = dict(
        count=n,
        total_value=total_value,
        total_div=total_div,
        monthly=monthly,
        avg_y_buy=avg_y_buy,
        avg_y_now=avg_y_now,
        avg_y_buy_excluded=avg_y_buy_excluded,
        avg_y_now_excluded=avg_y_now_excluded,
        div_ratio=total_div / total_value if total_value else None,
        target_div=st.get("target_dividend_total"),
        target_monthly=settings_view(st)["target_monthly_income"],
        target_y_buy=st.get("target_yield_buy"),
        target_y_now=st.get("target_yield_now"),
        target_y_value=st.get("target_yield_portfolio", 0.04),
    )
    accounts = list(ACCOUNT_TYPES)
    judgments = {}
    for i in items:
        judgments[i["code"]] = dict(
            judgment_on=(
                i["judgment_on"].isoformat() if i.get("judgment_on") else None
            ),
            judgment_note=i.get("judgment_note"),
            # 編集の初期値は stock_judgments 自身の値だけにする。
            # 表示用の buy_lots フォールバック合成値 (i["policy"]) を
            # 持ち込むと、保存でフォールバックが実データ化する。
            policy=i.get("judgment_policy"),
            funding_target=bool(i.get("funding_target")),
        )
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        dict(items=items, kpi=kpi, price_at=price_at, accounts=accounts,
             judgments=judgments,
             brokers=brokers,
             fetch_start_time=fetch_start_time, account_types=ACCOUNT_TYPES,
             confirm_dialogs_enabled=confirm_dialogs_enabled),
    )
