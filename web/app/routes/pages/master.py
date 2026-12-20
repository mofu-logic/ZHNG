"""配当・優待マスタ画面（/master）と行フラグメント（/master/rows）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.dividend_forecast import (
    dividend_join_sql,
    dividend_value_sql,
)
from app.core.yield_change import benefit_yield, dividend_yield
from app.db import db
from app.formatting import fnum
from app.templating import templates

router = APIRouter()

_SELECT_SQL = """
    SELECT d.code, div.dividend_forecast,
           div.dividend_disc_date,
           d.created_on, s.name, b.benefit_value, b.benefit_desc,
           b.benefit_status, b.benefit_record_months,
           b.benefit_official_url, l.price AS cur_price,
           tot.total_shares,
           EXISTS (SELECT 1 FROM holdings h WHERE h.code = d.code)
           AS held
    FROM dividend_benefits d
    LEFT JOIN stocks s ON s.code = d.code
    LEFT JOIN benefits b ON b.code = d.code
    LEFT JOIN current_prices l ON l.code = d.code
    LEFT JOIN (SELECT code, SUM(shares) AS total_shares
               FROM holdings GROUP BY code) tot ON tot.code = d.code
""" + dividend_join_sql("d.code")


_DIV_SQL = dividend_value_sql()

# ソート列キー -> ORDER BY 式。数値列は表示文字列ではなく生の値で
# 並べ、文字列列はクライアント側ソートのコードポイント順に合わせ
# C 照合とする。1株配当は最新開示の配当予想（無い銘柄は 0）。
# 優待は benefits 行が無い銘柄を表示どおり「未設定」として並べる。
_SORT_SQL = {
    "code": 'd.code COLLATE "C"',
    "created_on": "d.created_on",
    "name": 'COALESCE(s.name, \'\') COLLATE "C"',
    "benefit": 'COALESCE(b.benefit_status, \'未設定\') COLLATE "C"',
    "dividend": _DIV_SQL,
    "dividend_disc_date": "div.dividend_disc_date",
    "benefit_value": "COALESCE(b.benefit_value, 0)",
    "benefit_desc": 'COALESCE(b.benefit_desc, \'\') COLLATE "C"',
}


def _filter_sql(filters):
    """フィルタ条件（現行クライアント側の意味のまま）を WHERE 句にする。

    (WHERE 句, パラメータ) の組を返す。優待の状態は benefits 行が
    無い銘柄を表示どおり「未設定」として照合する。
    """
    clauses = []
    params = []
    if filters.get("dividend"):
        clauses.append(f"{_DIV_SQL} > 0")
    if filters.get("benefit"):
        clauses.append("b.benefit_status = 'あり'")
    if filters.get("benefit_status"):
        clauses.append("COALESCE(b.benefit_status, '未設定') = %s")
        params.append(filters["benefit_status"])
    if filters.get("held"):
        clauses.append(
            "EXISTS (SELECT 1 FROM holdings h WHERE h.code = d.code)")
    if not clauses:
        return "", ()
    return " WHERE " + " AND ".join(clauses), tuple(params)


def _order_sql(sort_key, sort_dir):
    expr = _SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY d.code"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    return f" ORDER BY {expr} {direction}, d.code"


def _with_yields(row):
    """利回り2列（現在値ベース）を付けた dict を返す。

    式は core.yield_change の共通式（Issue #586）。利回り
    （現在値）は最新開示の1株配当÷現在値で、配当予想が無い
    銘柄は None（表示は「―」）。優待込みの前提株数は保有合計
    株数（保有が無ければ100株）で、配当が無く優待だけある
    銘柄は配当0として計算し、配当も優待も無い銘柄は None。
    価格が無い銘柄は両列とも None。
    """
    r = dict(row)
    price = fnum(r.get("cur_price"))
    dividend = fnum(r.get("dividend_forecast"))
    r["yield_now"] = dividend_yield(dividend, price)
    r["yield_benefit"] = benefit_yield(
        dividend, fnum(r.get("benefit_value")), price,
        r.get("total_shares"))
    return r


def _load_rows(conn, filters, sort_key, sort_dir):
    where, params = _filter_sql(filters)
    rows = conn.execute(
        _SELECT_SQL + where + _order_sql(sort_key, sort_dir), params
    ).fetchall()
    return [_with_yields(r) for r in rows]


def _editor(rows):
    return {
        r["code"]: dict(
            benefit_value=fnum(r["benefit_value"]),
            benefit_desc=r["benefit_desc"],
            benefit_status=r["benefit_status"] or "未設定",
            benefit_record_months=list(r["benefit_record_months"] or []),
            benefit_official_url=r["benefit_official_url"],
        )
        for r in rows
    }


@router.get("/master", response_class=HTMLResponse)
def master(request: Request):
    with db() as conn:
        rows = _load_rows(conn, {}, None, None)
    return templates.TemplateResponse(
        request, "master.html",
        dict(rows=rows, editor=_editor(rows)),
    )


@router.get("/master/rows", response_class=HTMLResponse)
def master_rows(request: Request):
    """フィルタ・ソート条件でサーバ側（DB）を絞り込んだ行フラグメント。

    Issue #262 単位E: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。条件の意味は従来のクライアント側フィルタと同じ。
    """
    qp = request.query_params
    filters = dict(
        dividend=qp.get("dividend") in ("1", "true"),
        benefit=qp.get("benefit") in ("1", "true"),
        benefit_status=qp.get("benefit_status") or None,
        held=qp.get("held") in ("1", "true"),
    )
    with db() as conn:
        rows = _load_rows(
            conn, filters, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "master_rows.html", dict(rows=rows),
    )
