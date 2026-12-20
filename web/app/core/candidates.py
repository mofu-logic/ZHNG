"""購入候補のサービス層。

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
from app.core.dividend_forecast import dividend_join_sql


# ------------------------------------------------------------- candidates

_UPDATE_FIELDS = ("policy", "memo", "target_price", "priority")


# 現在値は current_prices（直近の終値）。終値が一度も無く
# 前日終値だけある候補は、前日終値を現在値として表示する
# （前日終値代替の維持）。
_CLOSE_SQL = "COALESCE(cp.price, snap.prev_close)"

# 配当予想は最新開示の配当予想（core.dividend_forecast の入口、
# div 結合）から引く。配当利回りはその配当を現在値で割って求め、
# スナップショット行に保存された利回りには依存しない（最新行の
# 配当列が空でも配当・利回りが消えない、Issue #577）。
_DIV_YIELD_SQL = (
    f"(CASE WHEN {_CLOSE_SQL} IS NOT NULL AND {_CLOSE_SQL} <> 0"
    " AND div.dividend_forecast IS NOT NULL"
    f" THEN div.dividend_forecast / {_CLOSE_SQL} * 100 END)"
)

# 優先度ランクの並び順（A > B > C > 未設定）。ソート列と
# サマリーの到達候補の並びで同じ式を使う。
_PRIORITY_ORDER_SQL = (
    "CASE c.priority WHEN 'A' THEN 0 WHEN 'B' THEN 1"
    " WHEN 'C' THEN 2 ELSE 3 END"
)

# ソート列キー -> ORDER BY 式（Issue #262 単位F、購入候補画面の
# サーバ側ソート）。数値列は表示文字列ではなく生の値で並べ、
# 値が無い行は現行のクライアント側ソートの data-v と同じく 0 扱い
# （現在値は直近の終値・無ければ前日終値、前日比は
# change_pct）。文字列列はクライアント側ソートのコードポイント順に
# 合わせ C 照合とし、優待は benefits 行が無い銘柄を表示どおり
# 「未設定」、判断更新日が無い行は表示どおり「―」として並べる。
_SORT_SQL = {
    "code": 'c.code COLLATE "C"',
    "name": 'COALESCE(s.name, \'\') COLLATE "C"',
    "benefit": 'COALESCE(ben.benefit_status, \'未設定\') COLLATE "C"',
    "close_price": f"COALESCE({_CLOSE_SQL}, 0)",
    "change": (
        f"COALESCE(CASE WHEN {_CLOSE_SQL} IS NOT NULL"
        " AND snap.prev_close IS NOT NULL AND snap.prev_close <> 0"
        f" THEN ({_CLOSE_SQL} - snap.prev_close)"
        " / snap.prev_close * 100 END, 0)"
    ),
    "dividend": "COALESCE(div.dividend_forecast, 0)",
    "dividend_disc_date": "div.dividend_disc_date",
    "dividend_yield": f"COALESCE({_DIV_YIELD_SQL}, 0)",
    "per": "COALESCE(snap.per, 0)",
    "pbr": "COALESCE(snap.pbr, 0)",
    "pbr_disc_date": "snap.pbr_disc_date",
    "equity_ratio": "COALESCE(snap.equity_ratio, 0)",
    "equity_ratio_disc_date": "snap.equity_ratio_disc_date",
    "roe": "COALESCE(snap.roe, 0)",
    "roe_disc_date": "snap.roe_disc_date",
    "policy": 'COALESCE(c.policy, \'\') COLLATE "C"',
    "priority": _PRIORITY_ORDER_SQL,
    "memo": 'COALESCE(c.memo, \'\') COLLATE "C"',
    "target_price": "COALESCE(c.target_price, 0)",
    "judgment": 'COALESCE(c.judgment_updated_on::text, \'―\') COLLATE "C"',
}


def _order_sql(sort_key, sort_dir):
    expr = _SORT_SQL.get(sort_key or "")
    if expr is None:
        return " ORDER BY c.added_at, c.code"
    direction = "DESC" if sort_dir == "desc" else "ASC"
    return f" ORDER BY {expr} {direction}, c.code"


# 指標フィルタのキー -> スナップショットの列（購入候補画面の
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
            f"{_CLOSE_SQL} IS NOT NULL AND c.target_price IS NOT NULL"
            f" AND {_CLOSE_SQL} <= c.target_price"
        )
    if filters.get("benefit"):
        clauses.append("ben.benefit_status = 'あり'")
    for field in ("policy", "priority"):
        if filters.get(field):
            clauses.append(f"c.{field} = %s")
            params.append(filters[field])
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
    """Purchase candidates with their latest daily snapshot.

    Registration writes no price store (Issue #137/#441); the
    current price is the latest imported close (current_prices),
    or the latest snapshot's previous close when no close exists
    yet.

    sort_key / sort_dir are only used by the candidates page for
    server-side sorting (Issue #262); the default keeps the
    registration order (added_at, code). filters (also only used by
    the candidates page) narrows the rows server-side in the DB.
    """
    where, params = _filter_sql(filters)
    return conn.execute(
        f"""
        SELECT c.code, c.added_at, c.policy, c.memo, c.target_price,
               c.priority,
               c.judgment_updated_on, s.name, ben.benefit_status,
               snap.snap_date,
               {_CLOSE_SQL} AS close_price,
               cp.price AS current_price,
               snap.prev_close,
               div.dividend_forecast,
               {_DIV_YIELD_SQL} AS dividend_yield, snap.per, snap.pbr,
               div.dividend_disc_date, snap.pbr_disc_date,
               snap.equity_ratio, snap.equity_ratio_disc_date,
               snap.roe, snap.roe_disc_date
        FROM candidates c
        LEFT JOIN stocks s ON s.code = c.code
        LEFT JOIN benefits ben ON ben.code = c.code
        LEFT JOIN LATERAL (
            SELECT * FROM daily_snapshots d
            WHERE d.code = c.code ORDER BY d.snap_date DESC LIMIT 1
        ) snap ON true
        LEFT JOIN current_prices cp ON cp.code = c.code
        """ + dividend_join_sql("c.code")
        + where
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


def delete_candidate(conn, code):
    cur = conn.execute("DELETE FROM candidates WHERE code = %s", (code,))
    return cur.rowcount > 0


def update_candidate(conn, code, **fields):
    """Partial update: only the fields present in `fields` are updated.

    Fields omitted by the caller keep their stored value; a field
    explicitly set to None is cleared. An empty update only checks
    that the row exists (so PUT {} keeps the row unchanged).
    """
    fields = {k: v for k, v in fields.items() if k in _UPDATE_FIELDS}
    row = conn.execute(
        f"SELECT {', '.join(_UPDATE_FIELDS)} FROM candidates"
        " WHERE code = %s",
        (code,),
    ).fetchone()
    if row is None:
        return False
    if not fields:
        return True
    sets = [f"{key} = %s" for key in fields]
    params = list(fields.values())
    if any(_field_changed(key, row[key], value)
           for key, value in fields.items()):
        sets.append("judgment_updated_on = %s")
        params.append(datetime.now(JST).date())
    params.append(code)
    cur = conn.execute(
        f"UPDATE candidates SET {', '.join(sets)} WHERE code = %s",
        tuple(params),
    )
    return cur.rowcount > 0


def _field_changed(key, current, new):
    """保存値と新しい値が実際に異なるか（判断更新日の更新判定）。

    希望購入価格は数値の型違いだけの同値（1200.0 と 1200）を
    「変わらない」扱いにするため、Decimal 経由で比べる。
    """
    if key == "target_price":
        if current is None or new is None:
            return (current is None) != (new is None)
        return Decimal(str(current)) != Decimal(str(new))
    return current != new


def candidates_at_target(conn):
    """Candidates whose latest close has reached their target price."""
    return conn.execute(
        f"""
        SELECT c.code, s.name, c.target_price, c.priority,
               {_CLOSE_SQL} AS close_price
        FROM candidates c
        LEFT JOIN stocks s ON s.code = c.code
        LEFT JOIN LATERAL (
            SELECT * FROM daily_snapshots d
            WHERE d.code = c.code ORDER BY d.snap_date DESC LIMIT 1
        ) snap ON true
        LEFT JOIN current_prices cp ON cp.code = c.code
        WHERE c.target_price IS NOT NULL
          AND {_CLOSE_SQL} IS NOT NULL
          AND {_CLOSE_SQL} <= c.target_price
        ORDER BY {_PRIORITY_ORDER_SQL}, c.code
        """
    ).fetchall()

