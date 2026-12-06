"""配当・優待マスタ画面（/master）と行フラグメント（/master/rows）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.formatting import fnum
from app.templating import templates

router = APIRouter()

_SELECT_SQL = """
    SELECT d.code, d.dividend_forecast, d.dividend_auto,
           d.created_on, s.name, b.benefit_value, b.benefit_desc,
           b.benefit_status,
           EXISTS (SELECT 1 FROM holdings h WHERE h.code = d.code)
           AS held
    FROM dividend_benefits d
    LEFT JOIN stocks s ON s.code = d.code
    LEFT JOIN benefits b ON b.code = d.code
"""

# ソート列キー -> ORDER BY 式。数値列は表示文字列ではなく生の値で
# 並べ、文字列列はクライアント側ソートのコードポイント順に合わせ
# C 照合とする。1株配当の並べ替え値は現行の data-v と同じく
# dividend_auto を優先し、無ければ dividend_forecast（どちらも
# 無ければ 0）。優待は benefits 行が無い銘柄を表示どおり「未設定」
# として並べる。
_SORT_SQL = {
    "code": 'd.code COLLATE "C"',
    "created_on": "d.created_on",
    "name": 'COALESCE(s.name, \'\') COLLATE "C"',
    "benefit": 'COALESCE(b.benefit_status, \'未設定\') COLLATE "C"',
    "dividend": "COALESCE(d.dividend_auto, d.dividend_forecast, 0)",
    "benefit_value": "COALESCE(b.benefit_value, 0)",
    "benefit_desc": 'COALESCE(b.benefit_desc, \'\') COLLATE "C"',
}


def _filter_sql(filters):
    """フィルタ条件（現行クライアント側の意味のまま）を WHERE 句にする。"""
    clauses = []
    if filters.get("dividend"):
        clauses.append("COALESCE(d.dividend_forecast, 0) > 0")
    if filters.get("benefit"):
        clauses.append("b.benefit_status = 'あり'")
    if filters.get("held"):
        clauses.append(
            "EXISTS (SELECT 1 FROM holdings h WHERE h.code = d.code)")
    if not clauses:
        return ""
    return " WHERE " + " AND ".join(clauses)


def _order_sql(sort_key, sort_dir):
    expr = _SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY d.code"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    return f" ORDER BY {expr} {direction}, d.code"


def _load_rows(conn, filters, sort_key, sort_dir):
    return conn.execute(
        _SELECT_SQL + _filter_sql(filters)
        + _order_sql(sort_key, sort_dir)
    ).fetchall()


def _editor(rows):
    return {
        r["code"]: dict(
            benefit_value=fnum(r["benefit_value"]),
            benefit_desc=r["benefit_desc"],
            benefit_status=r["benefit_status"] or "未設定",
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
        held=qp.get("held") in ("1", "true"),
    )
    with db() as conn:
        rows = _load_rows(
            conn, filters, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "master_rows.html", dict(rows=rows),
    )
