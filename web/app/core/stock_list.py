"""銘柄一覧（保有／優待／すべて）の取り出しとフィルタ。

保有行（口座×証券会社ごと）を土台に、優待モードは保有かつ
優待ありだけ、すべてモードは保有行＋候補のみ行を1つの
クエリで取り出す（Issue #1015）。保有かつ候補の銘柄は保有行
だけを出し、希望購入価格・優先度も同じ行に載せる。候補のみ
行の保有側の項目は NULL とし、画面・CSV では「―」になる。

取り出しは共通View stock_list_view から（ADR 049）。保有の
行（口座・証券会社・平均取得単価・株数）は holdings が持ち、
銘柄の事実（優待・判断・候補の優先度・保有合計株数）は View
が持つ。現在値・配当の読み口は LATERAL＋OFFSET 0 で銘柄ごと
に引き、フィルタ・並べ替えは DB 側で行う（ADR 008。表示行
ごとにクエリを発行する形や VIEW の再評価を作らない）。
購入候補モードの取り出しは core.candidates が持つ。
"""
import math

from app.config import ACCOUNT_TYPES
from app.core.current_prices import prices_join_sql
from app.core.dividend_forecast import (
    dividend_join_sql,
    dividend_value_sql,
)
from app.core.judgments import POLICY_PARTS, normalize_policy
from app.core.yield_change import (
    benefit_yield,
    benefit_yield_sql,
    dividend_yield,
    dividend_yield_sql,
    premise_shares_sql,
)
from app.formatting import fnum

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
# 候補のみ行の現在値は購入候補モードと同じく、終値が一度も
# 無ければ最新スナップショットの前日終値を代替する。
_CAND_PRICE_SQL = "COALESCE(l.price, div.prev_close)"
_Y_NOW_CAND_SQL = dividend_yield_sql(
    "div.dividend_forecast", _CAND_PRICE_SQL)
_YB_NOW_CAND_SQL = benefit_yield_sql(
    "div.dividend_forecast", "v.benefit_value", _CAND_PRICE_SQL,
    premise_shares_sql("v.total_shares"))
# 利回りフィルタは種別ごとに上限・下限を持つ（Issue #788 束4）。
# 並びは表の列順（取得／配当／優待込み）。
_YIELD_SQL = {"ybuy": _Y_BUY_SQL, "ynow": _Y_NOW_SQL,
              "ybnow": _YB_NOW_SQL}
_YIELD_CAND_SQL = {"ynow": _Y_NOW_CAND_SQL, "ybnow": _YB_NOW_CAND_SQL}
_YIELD_KEYS = tuple(
    f"{kind}_{bound}" for kind in _YIELD_SQL for bound in ("min", "max"))

# 保有行の取り出し。候補の情報（希望購入価格・優先度）も同じ
# 行に載せ、すべてモードで保有かつ候補の行に出す。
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
           {_POLICY_SQL} AS policy,
           v.is_candidate, v.target_price,
           v.candidate_priority AS priority
    FROM holdings h
    JOIN stock_list_view v ON v.code = h.code
""" + prices_join_sql("h.code", "l") + dividend_join_sql("h.code")

# 候補のみ行の取り出し（すべてモード）。保有側の項目は NULL。
# 保有のある銘柄は保有行だけを出すため、保有が無い候補に限る。
_CANDIDATE_ONLY_SQL = f"""
    SELECT NULL::bigint AS id, v.code,
           NULL::text AS account_type, NULL::text AS broker,
           NULL::numeric AS avg_price, NULL::integer AS shares,
           v.name, v.market,
           div.dividend_forecast,
           v.benefit_value, v.benefit_status, v.benefit_desc,
           v.benefit_record_months, v.benefit_official_url,
           v.benefit_updated_on,
           v.judgment_on, v.judgment_note, v.funding_target,
           {_CAND_PRICE_SQL} AS cur_price,
           l.captured_at AS price_at,
           v.total_shares,
           {_POLICY_SQL} AS policy,
           v.is_candidate, v.target_price,
           v.candidate_priority AS priority
    FROM stock_list_view v
""" + prices_join_sql("v.code", "l") + dividend_join_sql("v.code") + """
    WHERE v.is_candidate
      AND NOT EXISTS (SELECT 1 FROM holdings h WHERE h.code = v.code)
"""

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

# すべてモードの並べ替えは UNION の結果列（u.*）に対して行う。
# 希望購入価格・優先度は候補でない行では表示どおり該当なし
# （0／末尾）として並べる。優先度は A > B > C > 未設定。
_ALL_Y_BUY_SQL = dividend_yield_sql(
    "u.dividend_forecast", "u.avg_price")
_ALL_Y_NOW_SQL = dividend_yield_sql("u.dividend_forecast", "u.cur_price")
_ALL_YB_NOW_SQL = benefit_yield_sql(
    "u.dividend_forecast", "u.benefit_value", "u.cur_price",
    premise_shares_sql("u.total_shares"))
_ALL_SORT_SQL = {
    "code": 'u.code COLLATE "C"',
    "name": 'COALESCE(u.name, \'\') COLLATE "C"',
    "account": 'COALESCE(u.account_type, \'\') COLLATE "C"',
    "broker": 'COALESCE(u.broker, \'\') COLLATE "C"',
    "cur_price": "COALESCE(u.cur_price, 0)",
    "target_price": (
        "COALESCE(CASE WHEN u.is_candidate THEN u.target_price END, 0)"),
    "priority": (
        "CASE WHEN NOT u.is_candidate THEN 3"
        " WHEN u.priority = 'A' THEN 0"
        " WHEN u.priority = 'B' THEN 1"
        " WHEN u.priority = 'C' THEN 2 ELSE 3 END"),
    "avg_price": "COALESCE(u.avg_price, 0)",
    "shares": "COALESCE(u.shares, 0)",
    "value": "COALESCE(u.cur_price * u.shares, 0)",
    "pnl": "COALESCE((u.cur_price - u.avg_price) * u.shares, 0)",
    "pnl_ratio": (
        "COALESCE(CASE WHEN u.cur_price IS NOT NULL"
        " AND u.avg_price <> 0"
        " THEN (u.cur_price - u.avg_price) / u.avg_price END, 0)"
    ),
    "y_buy": f"COALESCE({_ALL_Y_BUY_SQL}, 0)",
    "y_now": f"COALESCE({_ALL_Y_NOW_SQL}, 0)",
    "div_amt": "COALESCE(u.dividend_forecast, 0) * COALESCE(u.shares, 0)",
    "benefit": "COALESCE(u.benefit_value, 0)",
    "yb_now": f"COALESCE({_ALL_YB_NOW_SQL}, 0)",
    "policy": 'COALESCE(u.policy, \'\') COLLATE "C"',
    "judgment_on": 'COALESCE(u.judgment_on::text, \'\') COLLATE "C"',
    "funding": "(CASE WHEN u.funding_target THEN '候補' ELSE '―' END)"
               ' COLLATE "C"',
    "benefit_status": 'u.benefit_status COLLATE "C"',
    "benefit_months": "u.benefit_record_months",
    "benefit_desc": 'COALESCE(u.benefit_desc, \'\') COLLATE "C"',
    "benefit_updated_on": "u.benefit_updated_on",
}


def _float_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _filter_sql(filters, candidate_only=False):
    """フィルタ条件（現行クライアント側の意味のまま）を WHERE 句にする。

    candidate_only はすべてモードの候補のみ行用で、保有側の
    条件（口座・証券会社・損益額・取得利回り）が指定されたら
    条件に合わない行として外す。
    """
    clauses = []
    params = []
    code_expr = "v.code" if candidate_only else "h.code"
    q = (filters.get("q") or "").strip().lower()
    if q:
        # LIKE のメタ文字はエスケープし、従来の部分一致（リテラル）
        # と同じ意味にする。
        escaped = (q.replace("\\", "\\\\").replace("%", "\\%")
                   .replace("_", "\\_"))
        clauses.append(
            f"LOWER(COALESCE(v.name, '') || ' ' || {code_expr})"
            " LIKE %s ESCAPE '\\'")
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
        if candidate_only:
            clauses.append("FALSE")
        else:
            clauses.append("h.account_type = %s")
            params.append(filters["account"])
    if filters.get("broker"):
        if candidate_only:
            clauses.append("FALSE")
        else:
            clauses.append("h.broker = %s")
            params.append(filters["broker"])
    if filters.get("funding") == "only":
        clauses.append("v.funding_target IS TRUE")
    if filters.get("benefit_status"):
        clauses.append("v.benefit_status = %s")
        params.append(filters["benefit_status"])
    if filters.get("pnl") in ("pos", "neg"):
        if candidate_only:
            clauses.append("FALSE")
        elif filters["pnl"] == "pos":
            clauses.append(f"COALESCE({_PNL_SQL}, 0) >= 0")
        else:
            clauses.append(f"COALESCE({_PNL_SQL}, 0) < 0")
    # 利回りが空欄（配当予想なし等）の行は、0としてではなく
    # 条件に合わないものとして外す（Issue #586）。複数種別の
    # 条件はANDで効く。候補のみ行に取得利回りは無いため、
    # その条件が指定されたら外す。
    for kind in _YIELD_SQL:
        yield_min = _float_or_none(filters.get(f"{kind}_min"))
        yield_max = _float_or_none(filters.get(f"{kind}_max"))
        if yield_min is None and yield_max is None:
            continue
        yield_sql = (_YIELD_CAND_SQL.get(kind) if candidate_only
                     else _YIELD_SQL[kind])
        if yield_sql is None:
            clauses.append("FALSE")
            continue
        if yield_min is not None:
            clauses.append(f"{yield_sql} * 100 >= %s")
            params.append(yield_min)
        if yield_max is not None:
            clauses.append(f"{yield_sql} * 100 <= %s")
            params.append(yield_max)
    if not clauses:
        return "", params
    return " WHERE " + " AND ".join(clauses), params


def _order_sql(sort_key, sort_dir, all_mode=False):
    sort_sql = _ALL_SORT_SQL if all_mode else _SORT_SQL
    expr = sort_sql.get(sort_key or "")
    if expr is None:
        if all_mode:
            return " ORDER BY u.code, u.account_type, u.id"
        return " ORDER BY h.code, h.account_type"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    # 優待更新日が空（いつ確認したか分からない）行は、古い順
    # （昇順）で先頭に出す（Issue #956）。
    nulls = ""
    if sort_key == "benefit_updated_on":
        nulls = " NULLS FIRST" if direction == "ASC" else " NULLS LAST"
    if all_mode:
        return (f" ORDER BY {expr} {direction}{nulls},"
                " u.code, u.account_type, u.id")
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
        # 候補のみ行は保有側の計算値を持たない（表示は「―」）。
        value = (price * shares
                 if price is not None and shares is not None else None)
        pnl = ((price - avg) * shares
               if price is not None and avg is not None
               and shares is not None else None)
        # 年間配当予想額は配当予想が無い銘柄を0とする。利回りは
        # 配当予想が無い銘柄を空欄とし、優待込みは保有合計株数を
        # 前提に配当0として計算する（Issue #586）。
        div_amt = ((dividend or 0.0) * shares
                   if shares is not None else None)
        item = dict(r)
        item.update(
            is_holding=shares is not None,
            value=value,
            pnl=pnl,
            pnl_ratio=((price - avg) / avg
                       if price is not None and avg else None),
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


def latest_holding_price_at(conn):
    """現在値の時点表示に使う取得時刻（保有行の最大、Issue #1023）。

    銘柄一覧の全モードで同じ日時を出すための定義で、保有／優待／
    すべてモードでは _build_items が保有行から出す price_at と
    同じ値になる。購入候補モードは保有行を読み込まないため、
    この1クエリで同じ値を取る。価格のある保有が無ければ None。
    """
    row = conn.execute(
        "SELECT MAX(l.captured_at) AS price_at FROM holdings h"
        + prices_join_sql("h.code", "l")
    ).fetchone()
    return row["price_at"]


def load_holding_items(conn, filters, sort_key, sort_dir):
    """保有行を組み立てる。設定画面のKPIカード表の補足も
    同じ保有行から出すため、画面をまたいで使う。"""
    where, params = _filter_sql(filters)
    rows = conn.execute(
        _SELECT_SQL + where + _order_sql(sort_key, sort_dir), params
    ).fetchall()
    return _build_items(rows)


def load_stock_list_items(conn, mode, filters, sort_key, sort_dir):
    """銘柄一覧の保有／優待／すべてモードの行を組み立てる。

    優待は保有かつ優待ありのみ（集約せず保有行のまま）、
    すべては保有行＋候補のみ行を1クエリで取り出す。
    """
    if mode == "holdings":
        return load_holding_items(conn, filters, sort_key, sort_dir)
    if mode == "benefits":
        where, params = _filter_sql(filters)
        # 母集団の条件は利用者のフィルタと AND で効かせる
        # （優待の状態で「なし」を選んだら0件になる）。
        population = "v.benefit_status = 'あり'"
        where = (where + f" AND {population}" if where
                 else f" WHERE {population}")
        rows = conn.execute(
            _SELECT_SQL + where + _order_sql(sort_key, sort_dir),
            params).fetchall()
        return _build_items(rows)
    where, params = _filter_sql(filters)
    cand_where, cand_params = _filter_sql(filters, candidate_only=True)
    # 候補のみ行の WHERE は母集団の条件に AND で足す。
    cand_sql = _CANDIDATE_ONLY_SQL + (
        cand_where.replace(" WHERE ", " AND ", 1) if cand_where else "")
    rows = conn.execute(
        "SELECT * FROM ("
        + _SELECT_SQL + where
        + " UNION ALL "
        + cand_sql
        + ") u" + _order_sql(sort_key, sort_dir, all_mode=True),
        params + cand_params).fetchall()
    return _build_items(rows)


# 保存対象のフィルタキー（#760。「フィルタをクリア」がある画面）。
FILTER_KEYS = ("q", "policy", "policy_match", "account", "broker",
               "funding", "pnl", "benefit_status") + _YIELD_KEYS
# 旧形式（利回り種別＋下限・上限）の入力キー。保存済みフィルタと
# URL指定の読み替えだけに使い、新しい形では保存しない（#788）。
LEGACY_YIELD_KEYS = ("yield_type", "yield_min", "yield_max")
INPUT_KEYS = FILTER_KEYS + LEGACY_YIELD_KEYS
_BENEFIT_STATUSES = ("未設定", "なし", "あり", "廃止")


def yield_values(qp):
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


def filters_from_query(qp, broker_names=None):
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
        **yield_values(qp),
    )


def filter_active(filters):
    return any(filters[k] for k in
               ("q", "policy", "account", "broker", "funding", "pnl",
                "benefit_status")
               + _YIELD_KEYS)
