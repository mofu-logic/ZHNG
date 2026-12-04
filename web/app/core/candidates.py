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


# ------------------------------------------------------------- candidates

def list_candidate_rows(conn):
    """Purchase candidates with their latest daily snapshot.

    A candidate registered before any batch fetch has no snapshot
    yet (registration itself writes none, Issue #137); its latest
    price point stands in for the close price and the fetch date.
    """
    return conn.execute(
        """
        SELECT c.code, c.added_at, c.policy, c.memo, c.target_price,
               c.judgment_updated_on, s.name,
               COALESCE(snap.snap_date, pp.captured_date) AS snap_date,
               COALESCE(snap.close_price, pp.price) AS close_price,
               snap.prev_close,
               snap.dividend_forecast, snap.dividend_yield, snap.per, snap.pbr,
               snap.equity_ratio
        FROM candidates c
        LEFT JOIN stocks s ON s.code = c.code
        LEFT JOIN LATERAL (
            SELECT * FROM daily_snapshots d
            WHERE d.code = c.code ORDER BY d.snap_date DESC LIMIT 1
        ) snap ON true
        LEFT JOIN LATERAL (
            SELECT price, captured_at::date AS captured_date
            FROM price_points p
            WHERE p.code = c.code ORDER BY p.captured_at DESC LIMIT 1
        ) pp ON true
        ORDER BY c.added_at, c.code
        """
    ).fetchall()


def candidate_exists(conn, code):
    return (
        conn.execute(
            "SELECT 1 FROM candidates WHERE code = %s", (code,)
        ).fetchone()
        is not None
    )


def register_candidate(conn, code, market, name):
    conn.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)"
        " ON CONFLICT(code) DO UPDATE SET"
        " name = COALESCE(EXCLUDED.name, stocks.name),"
        " market = COALESCE(EXCLUDED.market, stocks.market)",
        (code, name, market),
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
    fields = {k: v for k, v in fields.items()
              if k in ("policy", "memo", "target_price")}
    if not fields:
        row = conn.execute(
            "SELECT 1 FROM candidates WHERE code = %s", (code,)
        ).fetchone()
        return row is not None
    row = conn.execute(
        "SELECT policy, memo, target_price FROM candidates"
        " WHERE code = %s",
        (code,),
    ).fetchone()
    if row is None:
        return False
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
        """
        SELECT c.code, s.name, c.target_price,
               COALESCE(snap.close_price, pp.price) AS close_price
        FROM candidates c
        LEFT JOIN stocks s ON s.code = c.code
        LEFT JOIN LATERAL (
            SELECT * FROM daily_snapshots d
            WHERE d.code = c.code ORDER BY d.snap_date DESC LIMIT 1
        ) snap ON true
        LEFT JOIN LATERAL (
            SELECT price FROM price_points p
            WHERE p.code = c.code ORDER BY p.captured_at DESC LIMIT 1
        ) pp ON true
        WHERE c.target_price IS NOT NULL
          AND COALESCE(snap.close_price, pp.price) <= c.target_price
        ORDER BY c.code
        """
    ).fetchall()

