"""優待メモのサービス層（表示する回の選択・一覧・期限アラート・保存）。

core/benefits.py から切り出した（Issue #441）。関数は接続済みの
conn を受け取り、呼び出し側がコミットする。
"""

from datetime import datetime

from app.config import JST


BENEFIT_MEMO_FIELDS = (
    "shareholder_no", "deadline_1", "deadline_2", "delivery_waiting",
    "status", "form_arrival_1", "form_arrival_2",
    "item_arrival_1", "item_arrival_2",
)

_BENEFIT_MEMO_SELECT = (
    "b.benefit_status AS benefit_status,"
    " b.shareholder_no, b.deadline_1, b.deadline_2,"
    " COALESCE(b.delivery_waiting, FALSE) AS delivery_waiting,"
    " b.handling_status AS status,"
    " b.handling_status AS handling_status,"
    " b.form_arrival_1, b.form_arrival_2,"
    " b.item_arrival_1, b.item_arrival_2"
)


def _as_date(value):
    """日付値（date または ISO 文字列）を date にそろえる。"""
    if value is None or not isinstance(value, str):
        return value
    return datetime.fromisoformat(value).date()


def _round_dates(row, field):
    """両方の回について、値がある回だけ (回, 日付) の組を返す。"""
    pairs = [(i, _as_date(row.get(f"{field}_{i}"))) for i in (1, 2)]
    return [(i, d) for i, d in pairs if d is not None]


def benefit_memo_display_round(row, today=None):
    """優待メモの表に表示する回（1 または 2）を選ぶ。

    画面仕様（docs/screens/benefit-memos.md）: 期限がある回は
    期限で選ぶ（今日以降で最も近い期限の回、両方とも過ぎて
    いたら期限の遅い方）。期限が無い自動配送型は、優待品
    到着日が入っている遅い方の回。片方の回だけに期限または
    優待品到着日が入っている場合はその回。日付が何も無い
    場合は1回目（どの回でも表示は空になる）。

    混在ケース（片方の回に期限だけ、もう片方の回に優待品
    到着日だけがある）は仕様に明記が無いため、期限のある回を
    優先する（期限での選択を先に適用する）解釈とする。
    """
    if today is None:
        today = datetime.now(JST).date()
    deadlines = _round_dates(row, "deadline")
    if deadlines:
        future = [(i, d) for i, d in deadlines if d >= today]
        if future:
            return min(future, key=lambda p: p[1])[0]
        return max(deadlines, key=lambda p: p[1])[0]
    items = _round_dates(row, "item_arrival")
    if items:
        return max(items, key=lambda p: p[1])[0]
    return 1


def benefit_memo_display_dates(row, today=None):
    """表示する回の日付3点（期限／申込書到着日／優待品到着日）。"""
    idx = benefit_memo_display_round(row, today)
    fields = ("deadline", "form_arrival", "item_arrival")
    return {f: _as_date(row.get(f"{f}_{idx}")) for f in fields}


# ソート可能な列キー（Issue #262 単位G のサーバ側ソートを、表示
# する回だけを出す是正後の列構成に合わせたもの）。すべて文字列
# として表示テキストで並べる: 日付なしは空文字列、配達待ちは
# 「〇／―」、ステータスはホバー表示と同じ先頭20字＋「…」への
# 切り詰め後の文字列。日付列（期限／申込書到着日／優待品到着日）
# は表示する回の値で並べる。照合はコードポイント順とし、同値は
# 銘柄コード昇順で安定させる。
_BENEFIT_MEMO_SORT_KEYS = frozenset({
    "code", "name", "shareholder_no", "deadline",
    "delivery_waiting", "status", "form_arrival", "item_arrival",
})


def _benefit_memo_sort_value(row, sort_key, today):
    if sort_key == "code":
        return row["code"] or ""
    if sort_key == "name":
        return row.get("name") or ""
    if sort_key == "shareholder_no":
        return row.get("shareholder_no") or ""
    if sort_key == "delivery_waiting":
        return "〇" if row.get("delivery_waiting") else "―"
    if sort_key == "status":
        status = row.get("status") or ""
        return status[:20] + "…" if len(status) > 20 else status
    value = benefit_memo_display_dates(row, today)[sort_key]
    return value.isoformat() if value else ""


def list_benefit_memo_rows(conn, sort_key=None, sort_dir=None,
                           waiting=False):
    """Benefit memos for the display targets.

    A stock is a target only when its benefits row has
    benefit_status 「あり」 or 「廃止」 (#114) and the stock is
    currently held. The memo fields live on the benefits row itself.

    sort_key / sort_dir are only used by the benefit-memos page
    for server-side sorting (Issue #262); the default keeps the
    code order. waiting=True restricts the result to rows whose
    delivery is still awaited (the 「配達待ちのみ」 filter, applied
    in the WHERE clause on the server side).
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
        + (" AND COALESCE(b.delivery_waiting, FALSE)" if waiting else "")
        + " ORDER BY b.code"
    ).fetchall()
    if sort_key not in _BENEFIT_MEMO_SORT_KEYS:
        return rows
    today = datetime.now(JST).date()
    rows = sorted(rows, key=lambda r: r["code"])
    rows.sort(
        key=lambda r: _benefit_memo_sort_value(r, sort_key, today),
        reverse=(sort_dir == "desc"),
    )
    return rows


def benefit_deadline_alerts(conn, alert_days, today=None):
    """Benefit deadlines due within `alert_days` days.

    Judged over the benefit-memo display targets (the same rows
    list_benefit_memo_rows returns). deadline_1 and deadline_2 are
    judged independently: a deadline whose remaining days
    (deadline - today, in JST) are at or below the threshold alerts,
    including ones already past. Unset deadlines never alert. The
    result is ordered by deadline ascending.
    """
    if today is None:
        today = datetime.now(JST).date()
    alerts = []
    for r in list_benefit_memo_rows(conn):
        for field, label in (("deadline_1", "期限"), ("deadline_2", "期限2")):
            deadline = r[field]
            if deadline is None:
                continue
            remaining = (deadline - today).days
            if remaining <= alert_days:
                alerts.append(dict(
                    code=r["code"], name=r["name"], which=label,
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
    # The memo's status column was renamed to handling_status in the
    # benefits table (#114); the API still accepts "status" too.
    fields = {k: v for k, v in fields.items()
              if k in BENEFIT_MEMO_FIELDS or k == "handling_status"}
    if "status" in fields:
        fields.setdefault("handling_status", fields.pop("status"))
    # delivery_waiting is NOT NULL: an explicit null means "clear",
    # which for a flag is false.
    if fields.get("delivery_waiting", True) is None:
        fields["delivery_waiting"] = False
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
