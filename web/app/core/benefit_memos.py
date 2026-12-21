"""優待メモのサービス層（一覧・期限アラート・保存）。

core/benefits.py から切り出した（Issue #441）。関数は接続済みの
conn を受け取り、呼び出し側がコミットする。

手続きの記録は銘柄に紐づいた単一レコードで、履歴は取らない
（Issue #625）。申込書到着日・優待品到着日は複数登録でき、
date[] 配列で時系列（昇順）に持つ（Issue #629）。属性
（優待の有無・内容など）と手続きは benefits 1テーブルに
同居する。
"""

from datetime import datetime

from app.config import JST


BENEFIT_MEMO_FIELDS = (
    "shareholder_no", "benefit_type", "form_arrival_dates",
    "application_deadline", "item_arrival_dates",
    "application_status", "memo",
)

_BENEFIT_MEMO_SELECT = (
    "b.benefit_status AS benefit_status,"
    " b.shareholder_no, b.benefit_type, b.form_arrival_dates,"
    " b.application_deadline, b.item_arrival_dates,"
    " b.application_status, b.memo"
)


# ソート可能な列キー（Issue #262 単位G のサーバ側ソートを、
# 単一レコード化後の列構成に合わせたもの）。すべて文字列として
# 表示テキストで並べる: 日付なし・未設定は空文字列、届いた日は
# 表示の先頭（最も古い日付）、メモは
# ホバー表示と同じ先頭20字＋「…」への切り詰め後の文字列。
# 照合はコードポイント順とし、同値は銘柄コード昇順で安定させる。
_BENEFIT_MEMO_SORT_KEYS = frozenset({
    "code", "name", *BENEFIT_MEMO_FIELDS,
})


def _benefit_memo_sort_value(row, sort_key):
    value = row.get(sort_key)
    if value is None:
        return ""
    if isinstance(value, list):
        return min(value).isoformat() if value else ""
    if sort_key == "memo" and len(value) > 20:
        return value[:20] + "…"
    return value.isoformat() if hasattr(value, "isoformat") else value


def list_benefit_memo_rows(conn, sort_key=None, sort_dir=None,
                           waiting=False):
    """Benefit memos for the display targets.

    A stock is a target only when its benefits row has
    benefit_status 「あり」 or 「廃止」 (#114) and the stock is
    currently held. The memo fields live on the benefits row itself.

    sort_key / sort_dir are only used by the benefit-memos page
    for server-side sorting (Issue #262); the default keeps the
    code order. waiting=True restricts the result to rows whose
    application_status is 「配達待ち」 (the 「配達待ちのみ」
    filter, applied in the WHERE clause on the server side).
    """
    rows = conn.execute(
        f"""
        SELECT b.code, s.name, {_BENEFIT_MEMO_SELECT}
        FROM benefits b
        JOIN stocks s ON s.code = b.code
        WHERE b.benefit_status IN ('あり', '廃止')
          AND EXISTS (
              SELECT 1 FROM holdings h WHERE h.code = b.code
          )
        """
        + (" AND b.application_status = '配達待ち'" if waiting else "")
        + " ORDER BY b.code"
    ).fetchall()
    if sort_key not in _BENEFIT_MEMO_SORT_KEYS:
        return rows
    rows = sorted(rows, key=lambda r: r["code"])
    rows.sort(
        key=lambda r: _benefit_memo_sort_value(r, sort_key),
        reverse=(sort_dir == "desc"),
    )
    return rows


def benefit_deadline_alerts(conn, alert_days, today=None):
    """Application deadlines due within `alert_days` days.

    Judged over the benefit-memo display targets (the same rows
    list_benefit_memo_rows returns). A deadline whose remaining
    days (application_deadline - today, in JST) are at or below
    the threshold alerts, including ones already past. Unset
    deadlines never alert. The result is ordered by deadline
    ascending.
    """
    if today is None:
        today = datetime.now(JST).date()
    alerts = []
    for r in list_benefit_memo_rows(conn):
        deadline = r["application_deadline"]
        if deadline is None:
            continue
        remaining = (deadline - today).days
        if remaining <= alert_days:
            alerts.append(dict(
                code=r["code"], name=r["name"], which="申込期限",
                deadline=deadline, remaining_days=remaining,
            ))
    alerts.sort(key=lambda a: a["deadline"])
    return alerts


def get_benefit_memo_row(conn, code):
    """One stock with its memo (if any), regardless of the display rule."""
    return conn.execute(
        f"""
        SELECT s.code, s.name, {_BENEFIT_MEMO_SELECT}
        FROM stocks s
        LEFT JOIN benefits b ON b.code = s.code
        WHERE s.code = %s
        """,
        (code,),
    ).fetchone()


def upsert_benefit_memo(conn, code, **fields):
    """Create or partially update the memo for a stock.

    Only the fields present in `fields` are written: omitted fields
    keep their stored value, a field explicitly set to None is
    cleared. Returns False when the code is not in the stock master
    (the caller turns that into a 404). The memo is keyed on the
    stock alone, so a stock outside the display rule can still hold
    a memo; it just never shows on the list.
    """
    stock = conn.execute(
        "SELECT 1 FROM stocks WHERE code = %s", (code,)
    ).fetchone()
    if stock is None:
        return False
    fields = {k: v for k, v in fields.items()
              if k in BENEFIT_MEMO_FIELDS}
    # 届いた日は時系列（昇順）で持ち、明示した null は
    # 空配列として消す（Issue #629）。
    for field in ("form_arrival_dates", "item_arrival_dates"):
        if field in fields:
            fields[field] = sorted(fields[field] or [])
    if not fields:
        conn.execute(
            "INSERT INTO benefits(code) VALUES (%s)"
            " ON CONFLICT(code) DO NOTHING",
            (code,),
        )
        return True
    cols = list(fields)
    conn.execute(
        f"INSERT INTO benefits(code, {', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * (len(cols) + 1))})"
        " ON CONFLICT(code) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols),
        (code, *fields.values()),
    )
    return True
