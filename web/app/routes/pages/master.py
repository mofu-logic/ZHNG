"""配当・優待マスタ画面（/master）と行フラグメント（/master/rows）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.current_prices import prices_join_sql
from app.core.dividend_forecast import (
    dividend_join_sql,
    dividend_value_sql,
)
from app.core.yield_change import benefit_yield, dividend_yield
from app.db import db
from app.formatting import fnum
from app.routes.pages.common import initial_filter, saved_sort
from app.templating import templates

router = APIRouter()

# 一覧の母集団は benefits の優待「あり」（Issue #614）。
_SELECT_SQL = """
    SELECT b.code, div.dividend_forecast,
           div.dividend_disc_date,
           b.created_on, s.name, b.benefit_value, b.benefit_desc,
           b.benefit_status, b.benefit_record_months,
           b.benefit_official_url, l.price AS cur_price,
           tot.total_shares
    FROM benefits b
    LEFT JOIN stocks s ON s.code = b.code
""" + prices_join_sql("b.code", "l") + """
    LEFT JOIN (SELECT code, SUM(shares) AS total_shares
               FROM holdings GROUP BY code) tot ON tot.code = b.code
""" + dividend_join_sql("b.code")


_DIV_SQL = dividend_value_sql()

# ソート列キー -> ORDER BY 式。数値列は表示文字列ではなく生の値で
# 並べ、文字列列はクライアント側ソートのコードポイント順に合わせ
# C 照合とする。1株配当は最新開示の配当予想（無い銘柄は 0）。
_SORT_SQL = {
    "code": 'b.code COLLATE "C"',
    "created_on": "b.created_on",
    "name": 'COALESCE(s.name, \'\') COLLATE "C"',
    "benefit": 'b.benefit_status COLLATE "C"',
    "dividend": _DIV_SQL,
    "dividend_disc_date": "div.dividend_disc_date",
    "benefit_value": "COALESCE(b.benefit_value, 0)",
    "benefit_desc": 'COALESCE(b.benefit_desc, \'\') COLLATE "C"',
}


def _filter_sql(filters):
    """フィルタ条件を WHERE 句にする（母集団は優待「あり」）。

    (WHERE 句, パラメータ) の組を返す。状態フィルタは「あり」の
    母集団の中で効くため、「あり」以外では0件になる。
    """
    clauses = ["b.benefit_status = 'あり'"]
    params = []
    if filters.get("dividend"):
        clauses.append(f"{_DIV_SQL} > 0")
    if filters.get("benefit"):
        clauses.append("b.benefit_status = 'あり'")
    if filters.get("benefit_status"):
        clauses.append("b.benefit_status = %s")
        params.append(filters["benefit_status"])
    if filters.get("held"):
        clauses.append(
            "EXISTS (SELECT 1 FROM holdings h WHERE h.code = b.code)")
    return " WHERE " + " AND ".join(clauses), tuple(params)


def _order_sql(sort_key, sort_dir):
    expr = _SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY b.code"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    return f" ORDER BY {expr} {direction}, b.code"


def _with_yields(row):
    """利回り2列（配当利回り・優待込み利回り）を付けた dict を返す。

    式は core.yield_change の共通式（Issue #586）。配当利回りは
    最新開示の1株配当÷現在値で、配当予想が無い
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


# 保存対象のフィルタキー（#910。全フィルタ値保持）。
_FILTER_KEYS = ("dividend", "benefit", "benefit_status", "held")
_BENEFIT_STATUSES = ("未設定", "なし", "あり", "廃止")


def _filters_from_query(qp):
    """クエリ／保存済みフィルタを _filter_sql 用の dict にする。

    選択肢に無い優待の状態は条件なしへ落とす（無効な保存値で
    画面を壊さない）。
    """
    status = qp.get("benefit_status") or None
    return dict(
        dividend=qp.get("dividend") in ("1", "true"),
        benefit=qp.get("benefit") in ("1", "true"),
        benefit_status=status if status in _BENEFIT_STATUSES else None,
        held=qp.get("held") in ("1", "true"),
    )


@router.get("/master", response_class=HTMLResponse)
def master(request: Request):
    qp = initial_filter(request, "master", _FILTER_KEYS)
    filters = _filters_from_query(qp)
    with db() as conn:
        # 編集ダイアログの初期値は全件分が要る（クリア後に
        # 現れる行も編集できるよう、editor は絞り込み前から作る）。
        all_rows = _load_rows(conn, {}, *saved_sort(request, "master"))
        active = any(filters.values())
        rows = (_load_rows(conn, filters,
                           *saved_sort(request, "master"))
                if active else all_rows)
    return templates.TemplateResponse(
        request, "master.html",
        dict(rows=rows, editor=_editor(all_rows),
             total_rows=len(all_rows), filter_state=filters),
    )


@router.get("/master/rows", response_class=HTMLResponse)
def master_rows(request: Request):
    """フィルタ・ソート条件でサーバ側（DB）を絞り込んだ行フラグメント。

    Issue #262 単位E: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。条件の意味は従来のクライアント側フィルタと同じ。
    """
    qp = request.query_params
    filters = _filters_from_query(qp)
    with db() as conn:
        rows = _load_rows(
            conn, filters, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "master_rows.html", dict(rows=rows),
    )
