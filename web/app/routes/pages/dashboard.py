"""ダッシュボード画面（/）と保有銘柄一覧の行フラグメント（/holdings/rows）。"""
import math

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import ACCOUNT_TYPES, DISTRIBUTION_COURSES
from app.core.current_prices import prices_join_sql
from app.core.dividend_forecast import (
    dividend_join_sql,
    dividend_value_sql,
)
from app.core.investment_trusts import list_investment_trusts
from app.core.judgments import POLICY_PARTS, normalize_policy
from app.core.list_columns import HOLDING_COLUMNS, list_view_context
from app.core.yield_change import (
    benefit_yield,
    benefit_yield_sql,
    dividend_yield,
    dividend_yield_sql,
    premise_shares_sql,
)
from app.db import db
from app.formatting import fnum
from app.fetch_scheduler import NIGHTLY_BATCH_START_TIME
from app.routes.pages.common import filter_state, initial_filter, saved_sort
from app.core.kpi_cards import build_cards, load_config
from app.settings import get_settings
from app.templating import templates

router = APIRouter()



# 方針は銘柄に対して1つで、正は stock_judgments.policy
# （Issue #582）。買い履歴からの合成はしない。
_POLICY_SQL = "v.policy"

# 年間配当予想額は配当予想が無い銘柄を0として扱うが、利回りは
# 配当予想が無い銘柄を空欄（NULL）とし平均・フィルタから外す
# （Issue #586）。利回りの式は core.yield_change に集約する。
# 優待込みの前提株数は行ごとの株数ではなく保有合計株数。
_DIV_SQL = dividend_value_sql()
_BENEFIT_SQL = "COALESCE(v.benefit_value, 0)"
_PNL_SQL = "((l.price - h.avg_price) * h.shares)"
_Y_BUY_SQL = dividend_yield_sql("div.dividend_forecast", "h.avg_price")
_Y_NOW_SQL = dividend_yield_sql("div.dividend_forecast", "l.price")
_YB_NOW_SQL = benefit_yield_sql(
    "div.dividend_forecast", "v.benefit_value", "l.price",
    premise_shares_sql("v.total_shares"))
# 利回りフィルタは種別ごとに上限・下限を持つ（Issue #788 束4）。
# 並びは表の列順（取得／配当／優待込み）。
_YIELD_SQL = {"ybuy": _Y_BUY_SQL, "ynow": _Y_NOW_SQL, "ybnow": _YB_NOW_SQL}
_YIELD_KEYS = tuple(
    f"{kind}_{bound}" for kind in _YIELD_SQL for bound in ("min", "max"))

# ソート列キー -> ORDER BY 式。数値列は表示文字列ではなく生の値で
# 並べ、価格未取得など計算できない値は現行の data-v と同じく 0 扱い。
# 文字列列はクライアント側ソートのコードポイント順に合わせ C 照合。
_SORT_SQL = {
    "code": 'h.code COLLATE "C"',
    "name": 'COALESCE(v.name, \'\') COLLATE "C"',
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
    "judgment_on": 'COALESCE(v.judgment_on::text, \'\') COLLATE "C"',
    "funding": "(CASE WHEN v.funding_target THEN '候補' ELSE '―' END)"
               ' COLLATE "C"',
    "benefit_status": 'v.benefit_status COLLATE "C"',
    "benefit_months": "v.benefit_record_months",
    "benefit_desc": 'COALESCE(v.benefit_desc, \'\') COLLATE "C"',
    "benefit_updated_on": "v.benefit_updated_on",
}

# 取り出しは共通View stock_list_view から（Issue #956）。保有の
# 行（口座・証券会社・平均取得単価・株数）は holdings が持ち、
# 銘柄の事実（優待・判断・保有合計株数）は View が持つ。現在値・
# 配当の読み口は LATERAL＋OFFSET 0 で銘柄ごとに引く。
_SELECT_SQL = f"""
    SELECT h.id, h.code, h.account_type, h.broker, h.avg_price, h.shares,
           v.name, v.market,
           div.dividend_forecast,
           v.benefit_value, v.benefit_status, v.benefit_desc,
           v.benefit_record_months, v.benefit_official_url,
           v.benefit_updated_on,
           v.judgment_on, v.judgment_note, v.funding_target,
           l.price AS cur_price, l.captured_at AS price_at,
           v.total_shares,
           {_POLICY_SQL} AS policy
    FROM holdings h
    JOIN stock_list_view v ON v.code = h.code
""" + prices_join_sql("h.code", "l") + dividend_join_sql("h.code")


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
            "LOWER(COALESCE(v.name, '') || ' ' || h.code) LIKE %s ESCAPE '\\'")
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
        clauses.append("v.funding_target IS TRUE")
    if filters.get("benefit_status"):
        clauses.append("v.benefit_status = %s")
        params.append(filters["benefit_status"])
    if filters.get("pnl") == "pos":
        clauses.append(f"COALESCE({_PNL_SQL}, 0) >= 0")
    elif filters.get("pnl") == "neg":
        clauses.append(f"COALESCE({_PNL_SQL}, 0) < 0")
    # 利回りが空欄（配当予想なし等）の行は、0としてではなく
    # 条件に合わないものとして外す（Issue #586）。複数種別の
    # 条件はANDで効く。
    for kind, yield_sql in _YIELD_SQL.items():
        yield_min = _float_or_none(filters.get(f"{kind}_min"))
        yield_max = _float_or_none(filters.get(f"{kind}_max"))
        if yield_min is not None:
            clauses.append(f"{yield_sql} * 100 >= %s")
            params.append(yield_min)
        if yield_max is not None:
            clauses.append(f"{yield_sql} * 100 <= %s")
            params.append(yield_max)
    if not clauses:
        return "", params
    return " WHERE " + " AND ".join(clauses), params


def _order_sql(sort_key, sort_dir):
    expr = _SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY h.code, h.account_type"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    # 優待更新日が空（いつ確認したか分からない）行は、古い順
    # （昇順）で先頭に出す（Issue #956）。
    nulls = ""
    if sort_key == "benefit_updated_on":
        nulls = " NULLS FIRST" if direction == "ASC" else " NULLS LAST"
    return (f" ORDER BY {expr} {direction}{nulls},"
            " h.code, h.account_type, h.id")


def _build_items(rows):
    items = []
    price_at = None
    for r in rows:
        price = fnum(r["cur_price"])
        avg = fnum(r["avg_price"])
        shares = r["shares"]
        dividend = fnum(r["dividend_forecast"])
        benefit = fnum(r["benefit_value"])
        value = price * shares if price is not None else None
        pnl = (price - avg) * shares if price is not None else None
        # 年間配当予想額は配当予想が無い銘柄を0とする。利回りは
        # 配当予想が無い銘柄を空欄とし、優待込みは保有合計株数を
        # 前提に配当0として計算する（Issue #586）。
        div_amt = (dividend or 0.0) * shares
        item = dict(r)
        item.update(
            value=value,
            pnl=pnl,
            pnl_ratio=(price - avg) / avg if price is not None and avg else None,
            div_amt=div_amt,
            y_buy=dividend_yield(dividend, avg),
            y_now=dividend_yield(dividend, price),
            yb_now=benefit_yield(
                dividend, benefit, price, r.get("total_shares")),
        )
        items.append(item)
        if r["price_at"] and (price_at is None or r["price_at"] > price_at):
            price_at = r["price_at"]
    return items, price_at


def load_holding_items(conn, filters, sort_key, sort_dir):
    """保有行を組み立てる。設定画面のKPIカード表の補足も
    同じ保有行から出すため、画面をまたいで使う。"""
    where, params = _filter_sql(filters)
    rows = conn.execute(
        _SELECT_SQL + where + _order_sql(sort_key, sort_dir), params
    ).fetchall()
    return _build_items(rows)


# 保存対象のフィルタキー（#760。「フィルタをクリア」がある画面）。
_FILTER_KEYS = ("q", "policy", "policy_match", "account", "broker",
                "funding", "pnl", "benefit_status") + _YIELD_KEYS
# 旧形式（利回り種別＋下限・上限）の入力キー。保存済みフィルタと
# URL指定の読み替えだけに使い、新しい形では保存しない（#788）。
_LEGACY_YIELD_KEYS = ("yield_type", "yield_min", "yield_max")
_INPUT_KEYS = _FILTER_KEYS + _LEGACY_YIELD_KEYS
_BENEFIT_STATUSES = ("未設定", "なし", "あり", "廃止")


def _yield_values(qp):
    """利回り条件を種別ごとの下限・上限（文字列）にする。

    新キーが1つでもあれば新キーだけを使い、旧キーは二重に
    効かせない。旧形式だけの場合は yield_type（省略時は配当
    利回り）に対応する枠へ読み替える。種別が無効な旧形式と、
    数値として解釈できない値は条件なしへ落とす（#788）。
    """
    values = {key: "" for key in _YIELD_KEYS}
    if any(qp.get(key) for key in _YIELD_KEYS):
        for key in _YIELD_KEYS:
            raw = qp.get(key) or ""
            values[key] = raw if _float_or_none(raw) is not None else ""
        return values
    kind = qp.get("yield_type") or "ynow"
    if kind not in _YIELD_SQL:
        return values
    for bound in ("min", "max"):
        raw = qp.get(f"yield_{bound}") or ""
        if _float_or_none(raw) is not None:
            values[f"{kind}_{bound}"] = raw
    return values


def _filter_state(qp):
    """テンプレート復元用の状態。利回りは読み替え後の値を持つ。"""
    state = filter_state(qp, _FILTER_KEYS)
    state.update(_yield_values(qp))
    return state


def _filters_from_query(qp, broker_names=None):
    """クエリ／保存済みフィルタを _filter_sql 用の dict にする。

    選択肢に無い値（消えた証券会社名など）は条件なしへ落とし、
    保存値が古くても画面が壊れないようにする。
    """
    account = qp.get("account") or ""
    broker = qp.get("broker") or ""
    if broker_names is not None and broker not in broker_names:
        broker = ""
    return dict(
        q=qp.get("q") or "",
        # 旧表記の保存フィルタ・URL も新表記に正規化する（#1017）。
        policy=[v for v in (normalize_policy(v)
                             for v in qp.getlist("policy"))
                if v in POLICY_PARTS],
        policy_match=("all" if qp.get("policy_match") == "all"
                      else "any"),
        account=account if account in ACCOUNT_TYPES else "",
        broker=broker,
        funding="only" if qp.get("funding") == "only" else "",
        pnl=qp.get("pnl") if qp.get("pnl") in ("pos", "neg") else "",
        benefit_status=(qp.get("benefit_status")
                        if qp.get("benefit_status") in _BENEFIT_STATUSES
                        else ""),
        **_yield_values(qp),
    )


def _filter_active(filters):
    return any(filters[k] for k in
               ("q", "policy", "account", "broker", "funding", "pnl",
                "benefit_status")
               + _YIELD_KEYS)


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    qp = initial_filter(request, "holdings", _INPUT_KEYS)
    with db() as conn:
        st = get_settings(conn)
        brokers = conn.execute(
            "SELECT name FROM brokers ORDER BY sort_order, name"
        ).fetchall()
        filters = _filters_from_query(
            qp, broker_names={b["name"] for b in brokers})
        # KPI は全保有が対象で、保存フィルタの影響を受けない。
        all_items, price_at = load_holding_items(
            conn, {}, *saved_sort(request, "holdings"))
        if _filter_active(filters):
            items, _ = load_holding_items(
                conn, filters, *saved_sort(request, "holdings"))
        else:
            items = all_items
        trust_view = list_investment_trusts(
            conn, *saved_sort(request, "investment-trusts"))
        kpi_config = load_config(conn)

    # KPIカードは設定の並び順で、表示ONのものだけを出す。
    # 値と補足の組み立ては core.kpi_cards が正（設定画面と共通）。
    kpi_cards, kpi_notes = build_cards(
        all_items, trust_view, st, kpi_config)
    accounts = list(ACCOUNT_TYPES)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        dict(items=items, total_holdings=len(all_items),
             filter_state=_filter_state(qp),
             kpi_cards=[c for c in kpi_cards if c["visible"]],
             kpi_columns=kpi_config["columns"],
             kpi_notes=kpi_notes,
             price_at=price_at, accounts=accounts,
             brokers=brokers, trust_rows=trust_view["items"],
             editor=[{**item,
                      "base_date": item["base_date"].isoformat()}
                     for item in trust_view["items"]],
             nightly_batch_start_time=NIGHTLY_BATCH_START_TIME,
             account_types=ACCOUNT_TYPES,
             distribution_courses=DISTRIBUTION_COURSES,
             benefit_editor={
                 item["code"]: dict(
                     benefit_value=fnum(item["benefit_value"]),
                     benefit_desc=item["benefit_desc"],
                     benefit_status=item["benefit_status"] or "未設定",
                     benefit_record_months=list(
                         item["benefit_record_months"] or []),
                     benefit_official_url=item["benefit_official_url"],
                 ) for item in all_items
             },
             **list_view_context(request, "holdings", HOLDING_COLUMNS),
             ),
    )


@router.get("/holdings/rows", response_class=HTMLResponse)
def holdings_rows(request: Request):
    """フィルタ・ソート条件でサーバ側（DB）を絞り込んだ行フラグメント。

    Issue #262 単位D: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。条件の意味は従来のクライアント側フィルタと同じ。
    """
    qp = request.query_params
    filters = _filters_from_query(qp)
    with db() as conn:
        items, _price_at = load_holding_items(
            conn, filters, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "dashboard_rows.html", dict(items=items),
    )


@router.get("/investment-trusts/rows", response_class=HTMLResponse)
def investment_trusts_rows(request: Request):
    """投資信託の表の行フラグメント（サーバ側ソート、ADR-008）。

    保有銘柄一覧の投資信託の表だけを並べ替えて差し替える。
    条件はソート（sort / dir）だけを受け取る。
    """
    qp = request.query_params
    with db() as conn:
        view = list_investment_trusts(
            conn, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "investment_trusts_rows.html",
        dict(trust_rows=view["items"]),
    )
