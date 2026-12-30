"""注文と株式イベント画面（/orders-and-stock-events）と行フラグメント（ソート・約定状態フィルタ用）。"""
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import ACCOUNT_TYPES, JST, TRADE_STATUSES
from app.db import db
from app.routes.pages.common import saved_filter, saved_sort
from app.services import (
    correction_dialog_defaults,
    derive_trade_status,
    list_stock_events,
)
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


def _with_correction(conn, row, source_type, kind):
    """Rows that can be corrected (spec 3.3): linked trades
    (account type set, not cancelled) holding delta events;
    a legacy-only trade counts through the simulated
    conversion, as its preview does. The dialog's initial
    values come from the same resolution: the primary
    event's effective date / price and the trade's total
    executed shares."""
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


# ------------------------------------------------------------ ソート
# ソート列キー -> ORDER BY 式（Issue #262 単位G、注文と株式イベント画面の
# サーバ側ソート）。数値列は表示文字列ではなく生の値で並べ、
# 値が無い行は現行のクライアント側ソートの data-v と同じく 0
# 扱い（約定株数／注文株数は約定株数が代表値）。文字列列は表示
# テキストで並べ、C 照合（コードポイント順）とする: 日付なしは
# 「―」、メモはホバー表示と同じ先頭20字＋「…」への切り詰め後の
# 文字列、約定状態は導出後の表示値（取消済みはその後ろに付く）。
# 同値は初期順を保つ（クライアント側の安定ソートと同じになる
# よう、初期順を第2キーとして常に付ける）。

def _date_sql(column):
    return f"COALESCE({column}::text, '―') COLLATE \"C\""


def _text_sql(column):
    return f"COALESCE({column}, '') COLLATE \"C\""


def _memo_sql(column):
    return (
        f"(CASE WHEN {column} IS NULL THEN ''"
        f" WHEN length({column}) > 20"
        f" THEN left({column}, 20) || '…'"
        f" ELSE {column} END) COLLATE \"C\""
    )


def _derived_status_sql(order_shares_field):
    """導出後の約定状態の式（derive_trade_status と同じ規則。
    取消済みは含めない）。"""
    return (
        "(CASE WHEN executed_shares IS NULL THEN COALESCE(status, '')"
        " WHEN executed_shares = 0 THEN '注文中'"
        f" WHEN {order_shares_field} IS NOT NULL"
        f" AND executed_shares < {order_shares_field}"
        " THEN '一部約定' ELSE '約定済' END)"
    )


def _status_sql(order_shares_field):
    return (
        "(" + _derived_status_sql(order_shares_field)
        + " || CASE WHEN cancelled_at IS NOT NULL"
        " THEN ' 取消済み' ELSE '' END) COLLATE \"C\""
    )


def _status_filter_sql(order_shares_field, status):
    """約定状態フィルタの WHERE 句とパラメータ。不正な値は
    絞り込みなし（既存ソートの不正キー扱いに合わせる）。"""
    if status not in TRADE_STATUSES:
        return "", ()
    return f" WHERE {_derived_status_sql(order_shares_field)} = %s", (status,)


_BUY_SORT_SQL = {
    "order_start_date": _date_sql("order_start_date"),
    "executed_date": _date_sql("executed_date"),
    "code": _text_sql("buy_lots.code"),
    "name": _text_sql("COALESCE(stocks.name, buy_lots.name)"),
    "status": _status_sql("shares"),
    "account_type": _text_sql("account_type"),
    "broker": _text_sql("broker"),
    "avg_price": "COALESCE(avg_price, 0)",
    "executed_shares": "COALESCE(executed_shares, 0)",
    "policy": _text_sql("j.policy"),
    "trigger_note": _text_sql("trigger_note"),
    "note": _memo_sql("note"),
}

_SALE_SORT_SQL = {
    "order_start_date": _date_sql("order_start_date"),
    "executed_date": _date_sql("executed_date"),
    "code": _text_sql("sales.code"),
    "name": _text_sql("COALESCE(stocks.name, sales.name)"),
    "status": _status_sql("sell_shares"),
    "account_type": _text_sql("account_type"),
    "broker": _text_sql("broker"),
    "sell_price": "COALESCE(sell_price, 0)",
    "executed_shares": "COALESCE(executed_shares, 0)",
    "profit": "COALESCE(profit, 0)",
    "memo": _memo_sql("memo"),
}

_BUY_INITIAL_ORDER = "executed_date DESC NULLS LAST, id DESC"
_SALE_INITIAL_ORDER = "order_start_date DESC NULLS LAST, id DESC"


def _order_sql(sort_map, sort_key, sort_dir, initial_order):
    expr = sort_map.get(sort_key or "")
    if expr is None:
        return f" ORDER BY {initial_order}"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    return f" ORDER BY {expr} {direction}, {initial_order}"


def _load_buys(conn, sort_key=None, sort_dir=None, status=None):
    where, params = _status_filter_sql("shares", status)
    rows = _rows_with_derived_status(
        conn.execute(
            "SELECT buy_lots.*, COALESCE(stocks.name, buy_lots.name) AS name,"
            " j.policy AS policy"
            " FROM buy_lots"
            " LEFT JOIN stocks ON stocks.code = buy_lots.code"
            " LEFT JOIN stock_judgments j ON j.code = buy_lots.code"
            + where
            + _order_sql(_BUY_SORT_SQL, sort_key, sort_dir,
                         _BUY_INITIAL_ORDER),
            params,
        ).fetchall(), "shares")
    return [_with_correction(conn, b, "buy_lot", "buy") for b in rows]


def _load_sales(conn, sort_key=None, sort_dir=None, status=None):
    where, params = _status_filter_sql("sell_shares", status)
    rows = _rows_with_derived_status(
        conn.execute(
            "SELECT sales.*, COALESCE(stocks.name, sales.name) AS name"
            " FROM sales"
            " LEFT JOIN stocks ON stocks.code = sales.code"
            + where
            + _order_sql(_SALE_SORT_SQL, sort_key, sort_dir,
                         _SALE_INITIAL_ORDER),
            params,
        ).fetchall(), "sell_shares")
    return [_with_correction(conn, s, "sale", "sell") for s in rows]


# 株式イベントの並べ替えは、畳み込みや端数計算を含む表示行が
# list_stock_events の Python 側で組み立てられるため、同じ表示
# テキストをキーにしてサーバ側（このプロセス）で並べ替える。
# 安定ソートとし、同値は初期順（発生日昇順）を保つ。
def _event_kind_label(event):
    if event.get("kind") == "ratio":
        return "分割・併合"
    if event.get("kind") == "transfer":
        if event.get("source_type") == "reprice":
            return "単価付け替え"
        if event.get("source_type") == "code_change":
            return "銘柄変更"
        return "移管"
    if event.get("kind") == "other_acquisition":
        return "その他の取得"
    return event.get("kind") or ""


def _event_stock_label(event):
    return f"{event.get('code') or ''} {event.get('name') or ''}".strip()


def _event_account_label(event):
    label = event.get("account_type") or ""
    if event.get("broker"):
        label += f"／{event['broker']}"
    return label


def _event_content(event):
    kind = event.get("kind")
    if kind == "ratio":
        text = f"×{event.get('ratio')}"
        if event.get("fraction_shares"):
            text += f"（端数 {event['fraction_shares']}株"
            if event.get("fraction_profit") is not None:
                text += f"、損益額 {event['fraction_profit']}円"
            text += "）"
        return text
    if kind == "transfer":
        return event.get("detail") or ""
    if kind == "other_acquisition":
        return (f"{event.get('delta_shares')}株、"
                f"単価 {event.get('price')}円")
    return ""


_EVENT_SORT_KEYS = {
    "event_date": lambda e: (
        e["event_date"].isoformat() if e.get("event_date") else "―"),
    "kind": _event_kind_label,
    "stock": _event_stock_label,
    "account": _event_account_label,
    "content": _event_content,
}


def _sort_stock_events(rows, sort_key, sort_dir):
    key = _EVENT_SORT_KEYS.get(sort_key or "")
    if key is None:
        return rows
    return sorted(rows, key=key, reverse=(sort_dir == "desc"))


# -------------------------------------------------------------- 画面

def _initial_status(request, table_id, url_key):
    """初期表示の約定状態フィルタ（#773、#910）。

    URLクエリ（buys_status／sales_status）の明示指定を保存値
    （filter_<表id> の status）より優先する。不正な値は
    絞り込みなし（行フラグメントの status と同じ扱い）。
    """
    qp = request.query_params
    if url_key in qp:
        value = qp.get(url_key) or ""
    else:
        value = saved_filter(request, table_id,
                             ("status",)).get("status") or ""
    return value if value in TRADE_STATUSES else ""


@router.get("/orders-and-stock-events", response_class=HTMLResponse)
def orders(request: Request):
    buys_status = _initial_status(request, "buys", "buys_status")
    sales_status = _initial_status(request, "sales", "sales_status")
    with db() as conn:
        buys = _load_buys(conn, *saved_sort(request, "buys"),
                          buys_status)
        sales = _load_sales(conn, *saved_sort(request, "sales"),
                            sales_status)
        brokers = conn.execute(
            "SELECT name FROM brokers ORDER BY sort_order, name"
        ).fetchall()
        benefit_statuses = {
            r["code"]: r["benefit_status"]
            for r in conn.execute(
                "SELECT code, benefit_status FROM benefits"
            ).fetchall()
        }
        # 買い注文追加ダイアログで、入力した銘柄の現在の方針を
        # 表示するための対応表（優待の初期表示と同じ方式）。
        stock_policies = {
            r["code"]: r["policy"]
            for r in conn.execute(
                "SELECT code, policy FROM stock_judgments"
                " WHERE COALESCE(policy, '') <> ''"
            ).fetchall()
        }
        stock_events = _sort_stock_events(
            list_stock_events(conn),
            *saved_sort(request, "stock-events"))
    return templates.TemplateResponse(
        request, "orders.html",
        dict(buys=buys, sales=sales, account_types=ACCOUNT_TYPES,
             trade_statuses=TRADE_STATUSES,
             brokers=brokers, stock_events=stock_events,
             benefit_statuses=benefit_statuses,
             stock_policies=stock_policies,
             buys_status_filter=buys_status,
             sales_status_filter=sales_status,
             today=datetime.now(JST).date(),
             ),
    )


@router.get("/orders-and-stock-events/buys/rows", response_class=HTMLResponse)
def orders_buy_rows(request: Request):
    """ソート・約定状態フィルタ条件でサーバ側（DB）を絞り込み・
    並べ替えた買い表の行フラグメント。

    Issue #262 単位G: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。並べ替えの規則は従来のクライアント側ソートと
    同じ（_BUY_SORT_SQL のコメント参照）。status は導出後の
    約定状態（取消済みは含めない）で絞り込み、不正な値は
    絞り込みなしとする。
    """
    qp = request.query_params
    with db() as conn:
        buys = _load_buys(conn, qp.get("sort") or "", qp.get("dir") or "",
                          qp.get("status") or "")
    return templates.TemplateResponse(
        request, "orders_buys_rows.html", dict(buys=buys),
    )


@router.get("/orders-and-stock-events/sales/rows", response_class=HTMLResponse)
def orders_sale_rows(request: Request):
    """ソート・約定状態フィルタ条件でサーバ側（DB）を絞り込み・
    並べ替えた売り表の行フラグメント。

    Issue #262 単位G: 買い表と同じ形（_SALE_SORT_SQL 参照）。
    status の扱いも買い表と同じ。
    """
    qp = request.query_params
    with db() as conn:
        sales = _load_sales(conn, qp.get("sort") or "", qp.get("dir") or "",
                            qp.get("status") or "")
    return templates.TemplateResponse(
        request, "orders_sales_rows.html", dict(sales=sales),
    )


@router.get("/orders-and-stock-events/stock-events/rows", response_class=HTMLResponse)
def orders_stock_event_rows(request: Request):
    """ソート条件でサーバ側を並べ替えた株式イベント表の行フラグメント。

    Issue #262 単位G: 表示行の組み立て（畳み込み・端数計算）が
    Python 側にあるため、並べ替えも表示テキストをキーにサーバ側で
    行う（_EVENT_SORT_KEYS 参照）。
    """
    qp = request.query_params
    with db() as conn:
        stock_events = _sort_stock_events(
            list_stock_events(conn),
            qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "orders_stock_events_rows.html",
        dict(stock_events=stock_events),
    )
