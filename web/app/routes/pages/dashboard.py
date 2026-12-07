"""ダッシュボード画面（/）と保有株一覧の行フラグメント（/holdings/rows）。"""
import math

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


# 方針の表示値は stock_judgments を正とし、無ければ buy_lots の
# フォールバックで合成する（従来の SELECT と同じ合成規則）。
_POLICY_SQL = """
COALESCE(j.policy,
  (SELECT policy FROM buy_lots b WHERE b.code = h.code
   AND (b.account_type IS NULL OR b.account_type = h.account_type)
   AND b.broker IS NOT DISTINCT FROM h.broker
   ORDER BY (b.avg_price = h.avg_price AND b.shares = h.shares) DESC,
            b.executed_date DESC NULLS LAST, b.id DESC LIMIT 1))
"""

_DIV_SQL = "COALESCE(d.dividend_forecast, 0)"
_BENEFIT_SQL = "COALESCE(bn.benefit_value, 0)"
_PNL_SQL = "((l.price - h.avg_price) * h.shares)"
_Y_BUY_SQL = f"(CASE WHEN h.avg_price <> 0 THEN {_DIV_SQL} / h.avg_price END)"
_Y_NOW_SQL = (
    f"(CASE WHEN l.price IS NOT NULL AND l.price <> 0"
    f" THEN {_DIV_SQL} / l.price END)"
)
_YB_NOW_SQL = (
    f"(CASE WHEN l.price IS NOT NULL AND l.price <> 0 AND h.shares <> 0"
    f" THEN ({_DIV_SQL} * h.shares + {_BENEFIT_SQL})"
    f" / (l.price * h.shares) END)"
)
_YIELD_SQL = {"ynow": _Y_NOW_SQL, "ybuy": _Y_BUY_SQL, "ybnow": _YB_NOW_SQL}

# ソート列キー -> ORDER BY 式。数値列は表示文字列ではなく生の値で
# 並べ、価格未取得など計算できない値は現行の data-v と同じく 0 扱い。
# 文字列列はクライアント側ソートのコードポイント順に合わせ C 照合。
_SORT_SQL = {
    "code": 'h.code COLLATE "C"',
    "name": 's.name COLLATE "C"',
    "account": 'h.account_type COLLATE "C"',
    "broker": 'COALESCE(h.broker, \'\') COLLATE "C"',
    "cur_price": "COALESCE(l.price, 0)",
    "avg_price": "h.avg_price",
    "shares": "h.shares",
    "value": "COALESCE(l.price * h.shares, 0)",
    "pnl": f"COALESCE({_PNL_SQL}, 0)",
    "pnl_ratio": (
        "COALESCE(CASE WHEN l.price IS NOT NULL AND h.avg_price <> 0"
        " THEN (l.price - h.avg_price) / h.avg_price END, 0)"
    ),
    "y_buy": f"COALESCE({_Y_BUY_SQL}, 0)",
    "y_now": f"COALESCE({_Y_NOW_SQL}, 0)",
    "div_amt": f"({_DIV_SQL} * h.shares)",
    "benefit": _BENEFIT_SQL,
    "yb_now": f"COALESCE({_YB_NOW_SQL}, 0)",
    "policy": f'COALESCE({_POLICY_SQL}, \'\') COLLATE "C"',
    "purchase_date": 'COALESCE(purchase_date::text, \'\') COLLATE "C"',
    "judgment_on": 'COALESCE(j.judgment_on::text, \'\') COLLATE "C"',
    "funding": "(CASE WHEN j.funding_target THEN '候補' ELSE '―' END)"
               ' COLLATE "C"',
}

_SELECT_SQL = f"""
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
           {_POLICY_SQL} AS policy,
           (SELECT executed_date FROM buy_lots b WHERE b.code = h.code
            AND (b.account_type IS NULL OR b.account_type = h.account_type)
            AND b.broker IS NOT DISTINCT FROM h.broker
            ORDER BY (b.avg_price = h.avg_price AND b.shares = h.shares) DESC,
                     b.executed_date DESC NULLS LAST, b.id DESC LIMIT 1)
             AS purchase_date
    FROM holdings h
    JOIN stocks s ON s.code = h.code
    LEFT JOIN dividend_benefits d ON d.code = h.code
    LEFT JOIN benefits bn ON bn.code = h.code
    LEFT JOIN stock_judgments j ON j.code = h.code
    LEFT JOIN latest l ON l.code = h.code
"""


def _float_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _filter_sql(filters):
    """フィルタ条件（現行クライアント側の意味のまま）を WHERE 句にする。"""
    clauses = []
    params = []
    q = (filters.get("q") or "").strip().lower()
    if q:
        # LIKE のメタ文字はエスケープし、従来の部分一致（リテラル）
        # と同じ意味にする。
        escaped = (q.replace("\\", "\\\\").replace("%", "\\%")
                   .replace("_", "\\_"))
        clauses.append(
            "LOWER(s.name || ' ' || h.code) LIKE %s ESCAPE '\\'")
        params.append(f"%{escaped}%")
    policies = [p for p in filters.get("policy") or [] if p]
    if policies:
        parts = f"string_to_array(COALESCE({_POLICY_SQL}, ''), '・')"
        if filters.get("policy_match") == "all":
            clauses.append(f"{parts} @> %s::text[]")
        else:
            clauses.append(f"{parts} && %s::text[]")
        params.append(policies)
    if filters.get("account"):
        clauses.append("h.account_type = %s")
        params.append(filters["account"])
    if filters.get("broker"):
        clauses.append("h.broker = %s")
        params.append(filters["broker"])
    if filters.get("funding") == "only":
        clauses.append("j.funding_target IS TRUE")
    if filters.get("pnl") == "pos":
        clauses.append(f"COALESCE({_PNL_SQL}, 0) >= 0")
    elif filters.get("pnl") == "neg":
        clauses.append(f"COALESCE({_PNL_SQL}, 0) < 0")
    yield_sql = _YIELD_SQL.get(filters.get("yield_type") or "ynow",
                               _Y_NOW_SQL)
    yield_min = _float_or_none(filters.get("yield_min"))
    yield_max = _float_or_none(filters.get("yield_max"))
    if yield_min is not None:
        clauses.append(f"COALESCE({yield_sql}, 0) * 100 >= %s")
        params.append(yield_min)
    if yield_max is not None:
        clauses.append(f"COALESCE({yield_sql}, 0) * 100 <= %s")
        params.append(yield_max)
    if not clauses:
        return "", params
    return " WHERE " + " AND ".join(clauses), params


def _order_sql(sort_key, sort_dir):
    expr = _SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY h.code, h.account_type"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    return (f" ORDER BY {expr} {direction},"
            " h.code, h.account_type, h.id")


def _build_items(rows):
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
    return items, price_at


def _load_items(conn, filters, sort_key, sort_dir):
    where, params = _filter_sql(filters)
    rows = conn.execute(
        _SELECT_SQL + where + _order_sql(sort_key, sort_dir), params
    ).fetchall()
    return _build_items(rows)


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    with db() as conn:
        st = get_settings(conn)
        config = app_config(conn)
        fetch_start_time = config["fetch_start_time"]
        confirm_dialogs_enabled = config["confirm_dialogs_enabled"]
        items, price_at = _load_items(conn, {}, None, None)
        brokers = conn.execute(
            "SELECT name FROM brokers ORDER BY name"
        ).fetchall()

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


@router.get("/holdings/rows", response_class=HTMLResponse)
def holdings_rows(request: Request):
    """フィルタ・ソート条件でサーバ側（DB）を絞り込んだ行フラグメント。

    Issue #262 単位D: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。条件の意味は従来のクライアント側フィルタと同じ。
    """
    qp = request.query_params
    filters = dict(
        q=qp.get("q") or "",
        policy=[v for k, v in qp.multi_items() if k == "policy"],
        policy_match=qp.get("policy_match") or "any",
        account=qp.get("account") or "",
        broker=qp.get("broker") or "",
        funding=qp.get("funding") or "",
        pnl=qp.get("pnl") or "",
        yield_type=qp.get("yield_type") or "ynow",
        yield_min=qp.get("yield_min") or "",
        yield_max=qp.get("yield_max") or "",
    )
    with db() as conn:
        items, _price_at = _load_items(
            conn, filters, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "dashboard_rows.html", dict(items=items),
    )
