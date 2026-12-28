"""AIスクリーニング画面の表のデータ取得（Issue #667）。

母集団は保有銘柄（holdings）と購入候補（candidates）の和集合で、
銘柄ごとに1行とする。区分は保有銘柄／購入候補／両方。
現在値は current_prices（終値が無ければ最新スナップショットの
前日終値、購入候補画面と同じ代替）、配当・指標は読み口
current_indicators（項目ごとに値のある直近行）から引く。
配当利回り・優待込み利回りは共通式（core.yield_change）で
計算し、優待込みの前提株数は保有合計株数（無ければ100株）。

絞り込み・並べ替えはサーバ側（DB）で行う（ADR-008）。
点数・理由は直近の実行結果（core.ai_screening、直近1回だけ
保存）から後から重ねるため、ここでは空で返す。点数・理由の
並べ替えは重ねた結果をサーバプロセス内で並べ替える。
"""

from app.core.current_indicators import indicators_join_sql
from app.core.current_prices import prices_join_sql
from app.core.yield_change import (
    benefit_yield_sql,
    dividend_yield_sql,
    premise_shares_sql,
)
from app.formatting import fnum

# 現在値は current_prices。終値が一度も無く前日終値だけある
# 候補は、前日終値を現在値として表示する（購入候補画面と同じ）。
_CLOSE_SQL = "COALESCE(cp.price, snap.prev_close)"

# 利回りは表示・フィルタとも%単位で扱う。
_DIV_YIELD_SQL = dividend_yield_sql(
    "snap.dividend_forecast", _CLOSE_SQL, percent=True)
_BENEFIT_YIELD_SQL = (
    f"({benefit_yield_sql('snap.dividend_forecast', 'ben.benefit_value', _CLOSE_SQL, premise_shares_sql('tot.total_shares'))} * 100)"
)

_CATEGORY_SQL = (
    "(CASE WHEN u.held AND u.candidate THEN '両方'"
    " WHEN u.held THEN '保有銘柄' ELSE '購入候補' END)"
)

_UNIVERSE_SQL = """
    WITH universe AS (
        SELECT code, bool_or(held) AS held,
               bool_or(candidate) AS candidate
        FROM (
            SELECT code, true AS held, false AS candidate
            FROM holdings
            UNION ALL
            SELECT code, false AS held, true AS candidate
            FROM candidates
        ) members
        GROUP BY code
    )
"""

_FROM_SQL = """
    FROM universe u
    LEFT JOIN stocks s ON s.code = u.code
    LEFT JOIN stock_judgments j ON j.code = u.code
    LEFT JOIN benefits ben ON ben.code = u.code
""" + prices_join_sql("u.code", "cp") + """
    LEFT JOIN (SELECT code, SUM(shares) AS total_shares
               FROM holdings GROUP BY code) tot ON tot.code = u.code
""" + indicators_join_sql("u.code", "snap")

_SELECT_SQL = _UNIVERSE_SQL + f"""
    SELECT u.code, u.held, u.candidate,
           {_CATEGORY_SQL} AS category,
           s.name, s.industry, j.policy,
           {_CLOSE_SQL} AS close_price,
           snap.dividend_forecast, snap.per, snap.pbr,
           snap.equity_ratio, snap.market_cap_m,
           ben.benefit_status, ben.benefit_value,
           ben.benefit_record_months,
           {_DIV_YIELD_SQL} AS dividend_yield,
           {_BENEFIT_YIELD_SQL} AS benefit_yield
""" + _FROM_SQL

# ソート列キー -> ORDER BY 式。数値列は生の値で並べ、値が無い行は
# 他画面と同じく0扱い。文字列列は C 照合（コードポイント順）。
_SORT_SQL = {
    "category": f'{_CATEGORY_SQL} COLLATE "C"',
    "code": 'u.code COLLATE "C"',
    "name": 'COALESCE(s.name, \'\') COLLATE "C"',
    "policy": 'COALESCE(j.policy, \'\') COLLATE "C"',
    "industry": 'COALESCE(s.industry, \'\') COLLATE "C"',
    "price": f"COALESCE({_CLOSE_SQL}, 0)",
    "dividend_yield": f"COALESCE({_DIV_YIELD_SQL}, 0)",
    "benefit_yield": f"COALESCE({_BENEFIT_YIELD_SQL}, 0)",
    "per": "COALESCE(snap.per, 0)",
    "pbr": "COALESCE(snap.pbr, 0)",
    "equity_ratio": "COALESCE(snap.equity_ratio, 0)",
    "market_cap": "COALESCE(snap.market_cap_m, 0)",
    "benefit": 'COALESCE(ben.benefit_status, \'未設定\') COLLATE "C"',
    "record_month": (
        "COALESCE((SELECT MIN(m) FROM"
        " unnest(ben.benefit_record_months) AS m), 0)"),
}

# 実行結果（点数・理由）で並べ替える列。重ねた結果を
# サーバプロセス内で並べ替える。
RESULT_SORT_KEYS = ("score", "reason")

# 数値フィルタのキー -> 式。値が無い行は比較が NULL になるため、
# 条件を指定した場合は自然に対象外になる。
_METRIC_COLUMNS = {
    "yield": _DIV_YIELD_SQL,
    "benefit_yield": _BENEFIT_YIELD_SQL,
    "per": "snap.per",
    "pbr": "snap.pbr",
    "equity": "snap.equity_ratio",
    "price": _CLOSE_SQL,
    "market_cap": "snap.market_cap_m",
}

UNCLASSIFIED_INDUSTRY = "__unclassified__"


def _filter_sql(filters):
    """フィルタ条件を WHERE 句にする（(WHERE 句, パラメータ)）。"""
    clauses = []
    params = []
    if not filters:
        return "", ()
    category = filters.get("category")
    if category == "held":
        clauses.append("u.held AND NOT u.candidate")
    elif category == "candidate":
        clauses.append("u.candidate AND NOT u.held")
    elif category == "both":
        clauses.append("u.held AND u.candidate")
    policies = [p for p in filters.get("policy") or [] if p]
    if policies:
        parts = "string_to_array(COALESCE(j.policy, ''), '・')"
        if filters.get("policy_match") == "all":
            clauses.append(f"{parts} @> %s::text[]")
        else:
            clauses.append(f"{parts} && %s::text[]")
        params.append(policies)
    industry = filters.get("industry")
    if industry == UNCLASSIFIED_INDUSTRY:
        clauses.append("(s.industry IS NULL OR s.industry = '')")
    elif industry:
        clauses.append("s.industry = %s")
        params.append(industry)
    if filters.get("benefit_status"):
        clauses.append(
            "COALESCE(ben.benefit_status, '未設定') = %s")
        params.append(filters["benefit_status"])
    month = filters.get("record_month")
    if month is not None:
        clauses.append("%s = ANY(ben.benefit_record_months)")
        params.append(month)
    for key, column in _METRIC_COLUMNS.items():
        low = filters.get(f"{key}_min")
        if low is not None:
            clauses.append(f"{column} >= %s")
            params.append(low)
        high = filters.get(f"{key}_max")
        if high is not None:
            clauses.append(f"{column} <= %s")
            params.append(high)
    if not clauses:
        return "", ()
    return " WHERE " + " AND ".join(clauses), tuple(params)


def _order_sql(sort_key, sort_dir):
    expr = _SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY u.code"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    return f" ORDER BY {expr} {direction}, u.code"


def _row_out(row):
    r = dict(row)
    for key in ("close_price", "dividend_yield", "benefit_yield",
                "per", "pbr", "equity_ratio", "market_cap_m"):
        r[key] = fnum(r.get(key))
    r["benefit_record_months"] = list(
        r.get("benefit_record_months") or [])
    r["benefit_status"] = r.get("benefit_status") or "未設定"
    r["score"] = None
    r["reason"] = None
    return r


def list_screening_rows(conn, filters=None, sort_key=None,
                        sort_dir=None):
    """フィルタ・ソート条件で絞り込んだ表の行を返す。

    初期の並びは銘柄コード順。点数・理由は空で返し、実行結果は
    apply_run_results で重ねる。
    """
    where, params = _filter_sql(filters)
    rows = conn.execute(
        _SELECT_SQL + where + _order_sql(sort_key, sort_dir), params,
    ).fetchall()
    return [_row_out(r) for r in rows]


def screening_industries(conn):
    """母集団にある業種の一覧（フィルタの選択肢）。

    業種が無い銘柄がある場合は末尾に「未分類」を足す。
    戻り値は (値, 表示名) の組のリスト。
    """
    rows = conn.execute(
        _UNIVERSE_SQL
        + " SELECT DISTINCT s.industry FROM universe u"
          " LEFT JOIN stocks s ON s.code = u.code",
    ).fetchall()
    industries = sorted(
        {r["industry"] for r in rows if r["industry"]})
    options = [(name, name) for name in industries]
    if any(not r["industry"] for r in rows):
        options.append((UNCLASSIFIED_INDUSTRY, "未分類"))
    return options


def universe_codes(conn, codes):
    """codes のうち母集団（保有∪購入候補）にあるものの集合。"""
    if not codes:
        return set()
    rows = conn.execute(
        "SELECT code FROM holdings WHERE code = ANY(%s)"
        " UNION SELECT code FROM candidates WHERE code = ANY(%s)",
        (list(codes), list(codes)),
    ).fetchall()
    return {r["code"] for r in rows}


def apply_run_results(rows, run):
    """実行結果（点数・理由）を行へ重ねる。run が無ければそのまま。"""
    if not run:
        return rows
    by_code = {item["code"]: item for item in run["items"]}
    for row in rows:
        item = by_code.get(row["code"])
        if item is not None:
            row["score"] = item["score"]
            row["reason"] = item["reason"]
    return rows


def sort_by_result(rows, sort_key, sort_dir):
    """点数・理由で並べ替える。結果が無い行は末尾に置く。"""
    descending = sort_dir == "desc"
    with_value = [r for r in rows if r.get(sort_key) is not None]
    without = [r for r in rows if r.get(sort_key) is None]
    with_value.sort(key=lambda r: r["code"])
    with_value.sort(
        key=lambda r: r[sort_key], reverse=descending)
    without.sort(key=lambda r: r["code"])
    return with_value + without
