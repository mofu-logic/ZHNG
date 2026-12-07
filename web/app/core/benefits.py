"""配当・優待メモ・業種のサービス層。

services.py から切り出した benefits 節（Issue #181 単位3）。
振る舞いは変えない（純粋な移動）。

db.py と config.py にのみ依存する services.py の方針を引き継ぎ、
このモジュールは他のサービス層モジュールに依存しない（循環
import を作らない）。関数は接続済みの conn を受け取り、
呼び出し側がコミットする。
"""

import colorsys
from datetime import datetime

from app.config import (
    BENEFIT_STATUSES as BENEFIT_STATUSES,
    INDUSTRY_ALIASES,
    INDUSTRY_PALETTE,
    JST,
    REIT_INDUSTRY,
    TSE_INDUSTRIES,
    UNCLASSIFIED_INDUSTRY,
)


# ------------------------------------------------------------- benefits

# 優待ステータスの遷移制約（#114 仕様3）: 現在の状態ごとに
# 受け付ける値の集合。「廃止」は「あり」からだけ入れる。
BENEFIT_STATUS_TRANSITIONS = {
    "あり": {"あり", "廃止"},
    "なし": {"あり", "なし", "未設定"},
    "未設定": {"あり", "なし", "未設定"},
    "廃止": {"あり", "廃止"},
}


def current_benefit_status(conn, code):
    """現在の優待ステータス。benefits 行が無い銘柄は「未設定」。"""
    row = conn.execute(
        "SELECT benefit_status FROM benefits WHERE code = %s", (code,)
    ).fetchone()
    if row is None or not row["benefit_status"]:
        return "未設定"
    return row["benefit_status"]


def validate_benefit_status_transition(current, new):
    """遷移制約の検証。違反は ValueError（呼び出し側が 422 にする）。"""
    if new not in BENEFIT_STATUS_TRANSITIONS.get(current, set()):
        raise ValueError(
            f"優待は「{current}」から「{new}」へ変更できません"
        )


def _upsert_benefit_status(conn, code, new_status):
    """benefits へステータスを書き込む（行が無ければ作る）。"""
    conn.execute(
        "INSERT INTO benefits(code, benefit_status) VALUES (%s, %s)"
        " ON CONFLICT(code) DO UPDATE SET benefit_status = EXCLUDED.benefit_status",
        (code, new_status),
    )


def apply_benefit_status_change(conn, code, new_status):
    """ステータスを変えた場合だけ benefits へ反映する。

    現在と同じ値・未指定（None）では何もしない。行が無ければ作る。
    変更する場合は遷移制約を検証し、違反は ValueError（呼び出し側が
    422 にする）。戻り値は実際に変更したかどうか。
    """
    if new_status is None:
        return False
    current = current_benefit_status(conn, code)
    if new_status == current:
        return False
    validate_benefit_status_transition(current, new_status)
    _upsert_benefit_status(conn, code, new_status)
    return True


def apply_benefit_status_always(conn, code, new_status):
    """ステータスを常時 benefits へ反映する（#252）。

    買いの追加と実績に合わせるの入口専用: 遷移制約の検証はせず、
    現在と同じ値でも反映し、行が無ければ作る。他の優待項目は
    変えない。未指定（None）では何もしない。戻り値は反映したか。
    """
    if new_status is None:
        return False
    _upsert_benefit_status(conn, code, new_status)
    return True


def delete_benefit(conn, code):
    """配当・優待マスタの行（dividend_benefits と benefits）を消す。

    実際に消えたら True を返す。保有チェックは呼び出し側の責務。
    """
    conn.execute("DELETE FROM benefits WHERE code = %s", (code,))
    cur = conn.execute(
        "DELETE FROM dividend_benefits WHERE code = %s", (code,))
    return cur.rowcount > 0


def update_benefit(conn, code, **fields):
    """Partial update of the benefit fields (benefit_value /
    benefit_desc), whose source of truth is now the benefits table
    (#114). Fields omitted by the caller keep their stored value; a
    field explicitly set to None is cleared. Judgment fields are not
    handled here anymore (they live in stock_judgments). An empty
    update only checks that the master row exists.
    """
    fields = {k: v for k, v in fields.items()
              if k in ("benefit_value", "benefit_desc", "benefit_status")}
    row = conn.execute(
        "SELECT 1 FROM dividend_benefits WHERE code = %s", (code,)
    ).fetchone()
    if row is None:
        return False
    if "benefit_status" in fields:
        # 遷移制約は他の項目の保存より先に検証し、違反時は
        # 何も保存しない。現在と同じ値なら行は作らない。
        new_status = fields.pop("benefit_status")
        current = current_benefit_status(conn, code)
        validate_benefit_status_transition(current, new_status)
        if new_status != current:
            fields["benefit_status"] = new_status
    if not fields:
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
    deadlines = [
        (i, _as_date(row.get(f"deadline_{i}"))) for i in (1, 2)
    ]
    deadlines = [(i, d) for i, d in deadlines if d is not None]
    if deadlines:
        future = [(i, d) for i, d in deadlines if d >= today]
        if future:
            return min(future, key=lambda p: p[1])[0]
        return max(deadlines, key=lambda p: p[1])[0]
    items = [
        (i, _as_date(row.get(f"item_arrival_{i}"))) for i in (1, 2)
    ]
    items = [(i, d) for i, d in items if d is not None]
    if items:
        return max(items, key=lambda p: p[1])[0]
    return 1


def benefit_memo_display_dates(row, today=None):
    """表示する回の日付3点（期限／申込書到着日／優待品到着日）。"""
    idx = benefit_memo_display_round(row, today)
    return {
        "deadline": _as_date(row.get(f"deadline_{idx}")),
        "form_arrival": _as_date(row.get(f"form_arrival_{idx}")),
        "item_arrival": _as_date(row.get(f"item_arrival_{idx}")),
    }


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


def normalize_industry(raw):
    """The industry name a fetched value groups under.

    A code whose industry has not been fetched yet (None) groups
    under 「未分類」. Known fetched variants are unified to the
    official TSE name through INDUSTRY_ALIASES, so codes carrying
    different spellings of the same industry merge; any other value
    is used as-is.
    """
    if raw is None:
        return UNCLASSIFIED_INDUSTRY
    return INDUSTRY_ALIASES.get(raw, raw)


def industry_breakdown(conn):
    """Holdings grouped by industry, for the summary stacked bar chart.

    One row per industry as a dict with keys "industry", "value",
    "count" and "stocks": value is the sum over holding rows of
    latest price x shares, count is the number of holding rows
    (code x account type), and stocks is one dict per holding row
    with keys "code", "name", "value" and "account_type" (that
    row's latest price x shares; 0 when no price has been
    fetched). Rows of the same code sit next to each other: codes
    are ordered by their total value (the sum of the code's rows)
    descending, and rows inside one code are ordered by their own
    value descending, so the chart can stack one segment per
    holding row. The latest price is the newest price_points row,
    the same source the dashboard treats as the current price.
    Industry names are normalized first (see normalize_industry),
    so variant spellings merge into the official name; a code with
    no fetched price contributes 0 to the value and still counts
    as one holding row. Rows are ordered by value descending so
    the largest industry comes first.
    """
    rows = conn.execute(
        """
        WITH latest AS (
          SELECT DISTINCT ON (code) code, price
          FROM price_points ORDER BY code, captured_at DESC
        )
        SELECT s.code AS code,
               s.name AS name,
               s.industry AS industry,
               h.account_type AS account_type,
               h.shares AS shares,
               l.price AS price
        FROM holdings h
        JOIN stocks s ON s.code = h.code
        LEFT JOIN latest l ON l.code = h.code
        """
    ).fetchall()
    groups = {}
    for r in rows:
        name = normalize_industry(r["industry"])
        price = float(r["price"]) if r["price"] is not None else 0.0
        value = price * r["shares"]
        group = groups.setdefault(
            name, dict(industry=name, value=0.0, count=0, stocks=[])
        )
        group["value"] += value
        group["count"] += 1
        group["stocks"].append(
            dict(code=r["code"], name=r["name"], value=value,
                 account_type=r["account_type"])
        )
    result = list(groups.values())
    for group in result:
        code_totals = {}
        for s in group["stocks"]:
            code_totals[s["code"]] = code_totals.get(s["code"], 0.0) + s["value"]

        def row_order(stock):
            # Codes first, by their total value descending (code
            # ascending breaks ties); then the rows of one code by
            # their own value descending (account type ascending
            # breaks ties), so rows of one code stay together.
            return (-code_totals[stock["code"]], stock["code"],
                    -stock["value"], stock["account_type"])

        group["stocks"].sort(key=row_order)
    result.sort(key=lambda d: (-d["value"], d["industry"]))
    return result


def industry_shades(base_color, count):
    """A deterministic shade sequence derived from one base color.

    Returns ``count`` hex colors for the segments of one industry's
    bar: the first color is ``base_color`` itself (the darkest, for
    the largest segment) and each following color is strictly
    lighter than the previous one (HLS lightness increases
    monotonically toward a fixed ceiling, so the sequence does not
    depend on ``count`` for its first color). ``count`` of 0
    returns an empty list.
    """
    if count <= 0:
        return []
    shades = [base_color]
    r, g, b = (int(base_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    hue, lightness, saturation = colorsys.rgb_to_hls(r, g, b)
    ceiling = 0.88 if lightness < 0.88 else 0.97
    for i in range(1, count):
        step_lightness = lightness + (ceiling - lightness) * i / count
        sr, sg, sb = colorsys.hls_to_rgb(hue, step_lightness, saturation)
        shades.append(
            "#%02x%02x%02x" % (
                round(sr * 255), round(sg * 255), round(sb * 255)
            )
        )
    return shades


def industry_colors(industries):
    """Fixed colors for industry names, parallel to the input.

    The color is decided by the industry's position in the canonical
    order -- the TSE 33 in official order, then 「REIT」 in its fixed
    slot, then any other values outside the list sorted by name, and
    「未分類」 last -- cycling the DESIGN.md palette by position.
    Positions do not depend on which industries are held, so an
    industry keeps its color no matter how the portfolio changes.
    """
    unlisted = sorted(
        name
        for name in set(industries)
        if name not in TSE_INDUSTRIES
        and name not in (REIT_INDUSTRY, UNCLASSIFIED_INDUSTRY)
    )

    def position(name):
        if name in TSE_INDUSTRIES:
            return TSE_INDUSTRIES.index(name)
        if name == REIT_INDUSTRY:
            return len(TSE_INDUSTRIES)
        if name == UNCLASSIFIED_INDUSTRY:
            return len(TSE_INDUSTRIES) + 1 + len(unlisted)
        return len(TSE_INDUSTRIES) + 1 + unlisted.index(name)

    return [
        INDUSTRY_PALETTE[position(name) % len(INDUSTRY_PALETTE)]
        for name in industries
    ]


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

