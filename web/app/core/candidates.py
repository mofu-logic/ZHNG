"""購入候補のサービス層。

判断の事実（方針・メモ・希望購入価格・判断更新日）は候補では
持たず、銘柄の判断（stock_judgments、Issue #582・#624）を
読み書きする。candidates は検討中という状態と優先度だけを
持つ。候補の編集で判断を変えたら銘柄の判断へ反映し、一覧・
フィルタ・ソートも同じ値を引く。候補削除は状態変更に徹し、
判断の記録は消えない。

services.py から切り出した candidates 節（Issue #181 単位2）。
振る舞いは変えない（純粋な移動）。

db.py と config.py にのみ依存する services.py の方針を引き継ぎ、
このモジュールは他のサービス層モジュールに依存しない（循環
import を作らない）。関数は接続済みの conn を受け取り、
呼び出し側がコミットする。
"""

from datetime import datetime
from decimal import Decimal

from app.config import JST
from app.core.current_indicators import indicators_join_sql
from app.core.current_prices import prices_join_sql
from app.core.judgments import get_stock_judgment, normalize_policy
from app.core.yield_change import (
    benefit_yield_sql,
    dividend_yield_sql,
    premise_shares_sql,
    price_change_pct_sql,
)


# ------------------------------------------------------------- candidates

_UPDATE_FIELDS = ("policy", "memo", "target_price", "priority")


# 現在値は current_prices（直近の終値）。終値が一度も無く
# 前日終値だけある候補は、前日終値を現在値として表示する
# （前日終値代替の維持）。
_CLOSE_SQL = "COALESCE(cp.price, snap.prev_close)"

# 配当・指標は読み口 current_indicators（項目ごとに値のある
# 直近行、snap 結合）から引く。配当は最新開示の配当予想で、
# 配当利回りはその配当を現在値で割って求め、スナップショット行に
# 保存された利回りには依存しない。相場表取り込み直後で最新行の
# 配当・指標が空でも消えない（Issue #577）。
_DIV_YIELD_SQL = dividend_yield_sql(
    "snap.dividend_forecast", _CLOSE_SQL, percent=True)

# 優先度ランクの並び順（A > B > C > 未設定）。ソート列と
# サマリーの到達候補の並びで同じ式を使う。
_PRIORITY_ORDER_SQL = (
    "CASE v.candidate_priority WHEN 'A' THEN 0 WHEN 'B' THEN 1"
    " WHEN 'C' THEN 2 ELSE 3 END"
)

# 優待込み利回り（優待モードの列）。前提株数は保有合計株数
# （無ければ100株）で、式は core.yield_change の共通式。
_BENEFIT_YIELD_SQL = benefit_yield_sql(
    "snap.dividend_forecast", "v.benefit_value", _CLOSE_SQL,
    premise_shares_sql("v.total_shares"))

# ソート列キー -> ORDER BY 式（Issue #262 単位F、購入候補モードの
# サーバ側ソート）。数値列は表示文字列ではなく生の値で並べ、
# 値が無い行は現行のクライアント側ソートの data-v と同じく 0 扱い
# （現在値は直近の終値・無ければ前日終値、前日比は
# change_pct）。文字列列はクライアント側ソートのコードポイント順に
# 合わせ C 照合とし、優待は benefits 行が無い銘柄を表示どおり
# 「未設定」、判断更新日が無い行は表示どおり「―」として並べる。
_SORT_SQL = {
    "code": 'v.code COLLATE "C"',
    "name": 'COALESCE(v.name, \'\') COLLATE "C"',
    "benefit": 'v.benefit_status COLLATE "C"',
    "close_price": f"COALESCE({_CLOSE_SQL}, 0)",
    "change": (
        f"COALESCE({price_change_pct_sql(_CLOSE_SQL, 'snap.prev_close')}, 0)"
    ),
    "dividend_yield": f"COALESCE({_DIV_YIELD_SQL}, 0)",
    "per": "COALESCE(snap.per, 0)",
    "pbr": "COALESCE(snap.pbr, 0)",
    "equity_ratio": "COALESCE(snap.equity_ratio, 0)",
    "roe": "COALESCE(snap.roe, 0)",
    "policy": 'COALESCE(v.policy, \'\') COLLATE "C"',
    "priority": _PRIORITY_ORDER_SQL,
    "memo": 'COALESCE(v.memo, \'\') COLLATE "C"',
    "target_price": "COALESCE(v.target_price, 0)",
    "judgment": 'COALESCE(v.judgment_updated_on::text, \'―\') COLLATE "C"',
    "benefit_months": "v.benefit_record_months",
    "benefit_desc": 'COALESCE(v.benefit_desc, \'\') COLLATE "C"',
    "benefit_value": "COALESCE(v.benefit_value, 0)",
    "benefit_yield": f"COALESCE({_BENEFIT_YIELD_SQL}, 0)",
    "benefit_updated_on": "v.benefit_updated_on",
}


def _order_sql(sort_key, sort_dir):
    expr = _SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY v.candidate_added_at, v.code"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    # 優待更新日が空（いつ確認したか分からない）行は、古い順
    # （昇順）で先頭に出す（Issue #956）。
    nulls = ""
    if sort_key == "benefit_updated_on":
        nulls = " NULLS FIRST" if direction == "ASC" else " NULLS LAST"
    return f" ORDER BY {expr} {direction}{nulls}, v.code"


# 指標フィルタのキー -> スナップショットの列（購入候補モードの
# サーバ側フィルタ）。指標の値が無い行は比較が NULL になるため、
# 条件を指定した場合は自然に対象外になる（0 とみなして含めない）。
_METRIC_COLUMNS = {
    "yield": _DIV_YIELD_SQL,
    "per": "snap.per",
    "pbr": "snap.pbr",
    "equity": "snap.equity_ratio",
}


def _filter_sql(filters):
    """フィルタ条件を WHERE 句にする（(WHERE 句, パラメータ) を返す）。"""
    clauses = []
    params = []
    if not filters:
        return "", ()
    if filters.get("reached"):
        clauses.append(
            f"{_CLOSE_SQL} IS NOT NULL AND v.target_price IS NOT NULL"
            f" AND {_CLOSE_SQL} <= v.target_price"
        )
    if filters.get("benefit_status"):
        clauses.append("v.benefit_status = %s")
        params.append(filters["benefit_status"])
    if filters.get("policy"):
        clauses.append("v.policy = %s")
        params.append(filters["policy"])
    if filters.get("priority"):
        clauses.append("v.candidate_priority = %s")
        params.append(filters["priority"])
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


def list_candidate_rows(conn, sort_key=None, sort_dir=None, filters=None):
    """Purchase candidates with their current indicators.

    Registration writes no price store (Issue #137/#441); the
    current price is the latest imported close (current_prices),
    or the latest snapshot's previous close when no close exists
    yet. Dividend and indicators come from the current_indicators
    view (latest row having each item), so they do not blank out
    between quotation import and the nightly reflect (Issue #577).

    sort_key / sort_dir are only used by the candidates page for
    server-side sorting (Issue #262); the default keeps the
    registration order (added_at, code). filters (also only used by
    the candidates page) narrows the rows server-side in the DB.
    """
    where, params = _filter_sql(filters)
    # 取り出しは共通View stock_list_view から（Issue #956）。
    # 現在値・指標の読み口は LATERAL＋OFFSET 0 で銘柄ごとに引く。
    return conn.execute(
        f"""
        SELECT v.code, v.candidate_added_at AS added_at, v.policy,
               v.memo, v.target_price,
               v.candidate_priority AS priority,
               v.judgment_updated_on, v.name, v.benefit_status,
               v.benefit_value, v.benefit_desc,
               v.benefit_record_months, v.benefit_official_url,
               v.benefit_updated_on, v.total_shares,
               snap.snap_date,
               {_CLOSE_SQL} AS close_price,
               cp.price AS current_price,
               snap.prev_close,
               snap.dividend_forecast,
               {_DIV_YIELD_SQL} AS dividend_yield, snap.per, snap.pbr,
               snap.dividend_disc_date, snap.pbr_disc_date,
               snap.equity_ratio, snap.equity_ratio_disc_date,
               snap.roe, snap.roe_disc_date
        FROM stock_list_view v
        """ + prices_join_sql("v.code", "cp")
        + indicators_join_sql("v.code", "snap")
        + " WHERE v.is_candidate"
        + (where.replace(" WHERE ", " AND ", 1) if where else "")
        + _order_sql(sort_key, sort_dir),
        params,
    ).fetchall()


def candidate_exists(conn, code):
    return (
        conn.execute(
            "SELECT 1 FROM candidates WHERE code = %s", (code,)
        ).fetchone()
        is not None
    )


def register_candidate(conn, code, market, name, industry=None):
    conn.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, %s, %s)"
        " ON CONFLICT(code) DO UPDATE SET"
        " name = COALESCE(EXCLUDED.name, stocks.name),"
        " market = COALESCE(EXCLUDED.market, stocks.market),"
        " industry = COALESCE(EXCLUDED.industry, stocks.industry)",
        (code, name, market, industry),
    )
    conn.execute(
        "INSERT INTO candidates(code) VALUES (%s)"
        " ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    # 優待レコード (#605): 購入候補の銘柄は benefits 行を持つ。
    # 初期値は「未設定」（benefit_status の既定値）。既存行は
    # 上書きしない。
    conn.execute(
        "INSERT INTO benefits(code) VALUES (%s)"
        " ON CONFLICT(code) DO NOTHING",
        (code,),
    )


def delete_candidate(conn, code):
    cur = conn.execute("DELETE FROM candidates WHERE code = %s", (code,))
    return cur.rowcount > 0


def update_candidate(conn, code, **fields):
    """Partial update: only the fields present in `fields` are updated.

    Fields omitted by the caller keep their stored value; a field
    explicitly set to None is cleared. An empty update only checks
    that the row exists (so PUT {} keeps the row unchanged).
    policy / memo / target_price are the stock's judgment
    (stock_judgments, Issue #582 / #624): changing them here
    reflects to the stock, so deleting the candidate does not
    erase the judgment. priority alone stays on candidates.
    judgment_updated_on (on stock_judgments) advances when any
    field actually changes.
    """
    fields = {k: v for k, v in fields.items() if k in _UPDATE_FIELDS}
    if "policy" in fields:
        fields["policy"] = normalize_policy(fields["policy"])
    row = conn.execute(
        "SELECT priority FROM candidates WHERE code = %s",
        (code,),
    ).fetchone()
    if row is None:
        return False
    if not fields:
        return True
    judgment = get_stock_judgment(conn, code)
    current = {
        "policy": judgment["policy"] if judgment else None,
        "memo": judgment["memo"] if judgment else None,
        "target_price": judgment["target_price"] if judgment else None,
        "priority": row["priority"],
    }
    changed = {
        key for key, value in fields.items()
        if _field_changed(key, current[key], value)
    }
    if not changed:
        return True
    today = datetime.now(JST).date()
    if "priority" in fields:
        conn.execute(
            "UPDATE candidates SET priority = %s WHERE code = %s",
            (fields["priority"], code),
        )
    judgment_fields = {
        key: fields[key]
        for key in ("memo", "target_price") if key in fields
    }
    if "policy" in fields:
        judgment_fields["policy"] = fields["policy"] or None
        if "policy" in changed:
            judgment_fields["judgment_on"] = today
    judgment_fields["judgment_updated_on"] = today
    cols = list(judgment_fields)
    conn.execute(
        f"INSERT INTO stock_judgments(code, {', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * (len(cols) + 1))})"
        " ON CONFLICT(code) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols),
        (code, *judgment_fields.values()),
    )
    return True


def _field_changed(key, current, new):
    """保存値と新しい値が実際に異なるか（判断更新日の更新判定）。

    希望購入価格は数値の型違いだけの同値（1200.0 と 1200）を
    「変わらない」扱いにするため、Decimal 経由で比べる。
    """
    if key == "target_price":
        if current is None or new is None:
            return (current is None) != (new is None)
        return Decimal(str(current)) != Decimal(str(new))
    if key == "policy":
        return (current or None) != (new or None)
    return current != new


def candidates_at_target(conn):
    """Candidates whose latest close has reached their target price."""
    return conn.execute(
        f"""
        SELECT v.code, v.name, v.target_price,
               v.candidate_priority AS priority,
               {_CLOSE_SQL} AS close_price
        FROM stock_list_view v
        """ + prices_join_sql("v.code", "cp")
        + indicators_join_sql("v.code", "snap") + f"""
        WHERE v.is_candidate
          AND v.target_price IS NOT NULL
          AND {_CLOSE_SQL} IS NOT NULL
          AND {_CLOSE_SQL} <= v.target_price
        ORDER BY {_PRIORITY_ORDER_SQL}, v.code
        """
    ).fetchall()
