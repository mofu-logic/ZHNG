"""年間収入項目（資産と収入画面、Issue #1008）。

公的年金以外の収入の基礎値を、資産・費用と同様に事実として
共通に持つ。金額は手取り額で入力する前提とし、税・社会保険は
費用側で持つ（費用と税金画面と齟齬が出ない形）。

配当と分配金は必須項目として最上部に固定し（項目名変更・
削除不可）、年額（円／年）で持つ。他の項目は住居費・個別費用
と同じ4タイプ（定期的／期間限定／将来開始／一度だけ）で、
時期は年目指定とする。任意項目の定期的は期間限定・将来開始と
同じく毎月／毎年＋金額とし、毎月は年額換算で12倍する。
小計は1年目の年額で、将来開始（2年目以降）と一度だけは
含めず、一度だけは別合計で示す。入力途中の任意項目は空欄を
未設定（NULL）のまま残し、必須入力がそろうまでは小計・
グラフ計算に含めない。

配当予想からの取り込みは、年間収入予想（KPI）と同じ定義で
税引き後の額を入れる。分配金予想は投資信託の分配金
（毎月の額）の合計×12を入れる。取り込み後は手で直せる。

配当・分配金の上昇率はこの画面のグラフの見え方だけに使い、
資産推移グラフ側の前提とは連動しない。入力した値は Cookie
（income-growth_dividend／income-growth_distribution、保存
期間1年）に保存し、初期描画でサーバが復元する（期間保存・
フィルタ保持と同じ方式、Issue #1024）。URL明示指定
（dividend_growth_percent／distribution_growth_percent）が
保存値より優先する。
"""
import re
from datetime import datetime

from app.config import JST
from app.core.dividend_forecast import dividend_join_sql
from app.core.investment_trusts import list_investment_trusts
from app.formatting import round_half_up
from app.settings import DEFAULT_TAX_RATE, get_settings

ITEM_TYPES = (
    {"key": "periodic", "label": "定期的"},
    {"key": "until", "label": "期間限定"},
    {"key": "from", "label": "将来開始"},
    {"key": "once", "label": "一度だけ"},
)
ITEM_TYPE_LABELS = {t["key"]: t["label"] for t in ITEM_TYPES}

# 必須項目（種別, 項目名）。最上部にこの順で固定する。
FIXED_ITEMS = (
    ("dividend", "配当"),
    ("distribution", "分配金"),
)
FIXED_KINDS = tuple(kind for kind, _ in FIXED_ITEMS)
FIXED_NAMES = dict(FIXED_ITEMS)

_INITIALIZED_KEY = "income_items_initialized"
# 年ごとの年間収入グラフの最小の年数。項目の年数がこれより
# 大きければその年まで伸ばす（上限100年目）。
GRAPH_MIN_YEARS = 30
GRAPH_MAX_YEARS = 100

# 上昇率（年率%）の入力範囲。画面の min／max と資産推移グラフ
# 側の前提（schemas.py）と同じ -5〜20。
GROWTH_MIN_PERCENT = -5
GROWTH_MAX_PERCENT = 20
# 上昇率の保存先 Cookie 名と URL 明示指定のパラメータ名
# （種別ごと）。書き込みは income_section.html のスクリプトが
# 行い、ここでは読み取りと検証だけを持つ。
GROWTH_COOKIE_NAMES = {
    "dividend": "income-growth_dividend",
    "distribution": "income-growth_distribution",
}
GROWTH_QUERY_PARAMS = {
    "dividend": "dividend_growth_percent",
    "distribution": "distribution_growth_percent",
}
_GROWTH_VALUE_RE = re.compile(r"^-?\d+(\.\d+)?$")


def _growth_percent_text(value):
    """上昇率の文字列が範囲内の数値なら正規化して返し、
    そうでなければ None（保存なしとして扱う）。"""
    if not value or not _GROWTH_VALUE_RE.match(value):
        return None
    number = float(value)
    if not GROWTH_MIN_PERCENT <= number <= GROWTH_MAX_PERCENT:
        return None
    text = value
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    sign = "-" if text.startswith("-") else ""
    whole, dot, frac = text.lstrip("-").partition(".")
    text = sign + (whole.lstrip("0") or "0") + dot + frac
    return "0" if text == "-0" else text


def resolve_income_growth_percent(query_value, cookie_value):
    """初期表示の上昇率（年率%の文字列）。URL明示指定を
    Cookie の保存値より優先し、不正な値は保存なしとして
    初期値0%へ落とす（期間保存と同じ方式）。"""
    for value in (query_value, cookie_value):
        text = _growth_percent_text(value)
        if text is not None:
            return text
    return "0"


class IncomeItemNotFound(Exception):
    """指定した年間収入項目が無い。"""


class IncomeValidationError(Exception):
    """利用者に理由を示して拒否する入力。"""


class IncomeItemProtectedError(Exception):
    """削除できない必須項目を削除しようとした。"""


def is_complete(item):
    """必須入力がそろっているか（小計・グラフに含めるか）。"""
    if not (item.get("name") or "").strip():
        return False
    if item.get("item_type") is None or item.get("amount_yen") is None:
        return False
    if item["item_type"] in ("periodic", "until", "from") \
            and item.get("period") is None:
        return False
    if item["item_type"] in ("until", "from", "once") \
            and item.get("years") is None:
        return False
    return True


def annual_amount_yen(item, year_index):
    """year_index 年目（1年目=1）の年額。入らない年・未完成は0。

    上昇率はここでは掛けない（配当・分配金の上昇率は表示・
    試算の側で掛ける）。
    """
    if not is_complete(item):
        return 0
    amount = item["amount_yen"]
    annual = amount * 12 if item.get("period") == "monthly" else amount
    if item["item_type"] == "periodic":
        return annual
    if item["item_type"] == "until":
        return annual if year_index <= item["years"] else 0
    if item["item_type"] == "from":
        return annual if year_index >= item["years"] else 0
    # once
    return amount if year_index == item["years"] else 0


def first_year_amount_yen(item):
    """1年目の年額。1年目に入らない・未完成は None（画面では「―」）。

    一度だけは1年目でも小計に含めないため None とする。
    """
    if not is_complete(item) or item["item_type"] == "once":
        return None
    amount = annual_amount_yen(item, 1)
    if item["item_type"] == "from" and item["years"] > 1:
        return None
    return amount


def yearly_totals(items, dividend_growth_percent=0,
                  distribution_growth_percent=0):
    """年ごとの年間収入を配当・分配金・その他の内訳で返す。

    1年目から少なくとも GRAPH_MIN_YEARS 年目まで。項目の年数が
    大きければその年まで伸ばす。任意項目は「その他」にまとめ、
    内訳の合計（amount_yen）が年ごとの年間収入の合計になる。
    上昇率（年率%）は配当・分配金それぞれにだけ掛け、その他には
    掛けない。1年目には掛けない。画面のグラフ（JS 側の
    yearlySeries）と同じ決まりで、内訳ごとに円未満を四捨五入し、
    合計は丸めた内訳の和とする。
    """
    years = [i["years"] for i in items
             if is_complete(i) and i.get("years")]
    last = min(max([GRAPH_MIN_YEARS, *years]), GRAPH_MAX_YEARS)
    growth = {
        "dividend": dividend_growth_percent,
        "distribution": distribution_growth_percent,
    }
    yearly = []
    for year in range(1, last + 1):
        parts = {"dividend": 0.0, "distribution": 0.0, "other": 0.0}
        for item in items:
            amount = annual_amount_yen(item, year)
            kind = item.get("kind")
            if kind in growth:
                amount *= (1 + growth[kind] / 100) ** (year - 1)
                parts[kind] += amount
            else:
                parts["other"] += amount
        dividend = round_half_up(parts["dividend"])
        distribution = round_half_up(parts["distribution"])
        other = round_half_up(parts["other"])
        yearly.append({
            "year_index": year,
            "dividend_yen": dividend,
            "distribution_yen": distribution,
            "other_yen": other,
            "amount_yen": dividend + distribution + other,
        })
    return yearly


def ensure_defaults(conn):
    """必須項目（配当・分配金）を初回だけ用意する。"""
    row = conn.execute(
        "SELECT value FROM settings WHERE key = %s",
        (_INITIALIZED_KEY,),
    ).fetchone()
    if row is not None:
        return
    count = conn.execute(
        "SELECT count(*) AS n FROM income_items").fetchone()["n"]
    if count == 0:
        for order, (kind, name) in enumerate(FIXED_ITEMS, start=1):
            conn.execute(
                "INSERT INTO income_items"
                "(kind, name, amount_yen, period, item_type,"
                " sort_order) VALUES (%s, %s, 0, 'annual',"
                " 'periodic', %s)",
                (kind, name, order),
            )
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (%s, '1')"
        " ON CONFLICT(key) DO NOTHING",
        (_INITIALIZED_KEY,),
    )
    conn.commit()


def _item_out(row):
    item = dict(row)
    return {
        "id": item["id"],
        "kind": item["kind"],
        "name": item["name"],
        "amount_yen": item["amount_yen"],
        "period": item["period"],
        "item_type": item["item_type"],
        "item_type_label": ITEM_TYPE_LABELS.get(item["item_type"]),
        "years": item["years"],
        "imported_at": item.get("imported_at"),
        "is_complete": is_complete(item),
        "first_year_amount_yen": first_year_amount_yen(item),
        "deletable": item["kind"] not in FIXED_KINDS,
        "name_editable": item["kind"] not in FIXED_KINDS,
    }


def view_from_rows(rows):
    """項目行から表示（項目・小計・一度だけの別合計・年ごと）を返す。

    現在の年間収入と保存済み年間収入で共通に使う。配当・分配金は
    常に最上部（この順）に置き、任意項目は並び順のまま続ける。
    """
    ordered = sorted(
        rows,
        key=lambda r: (
            FIXED_KINDS.index(r["kind"])
            if r["kind"] in FIXED_KINDS else len(FIXED_KINDS),
            r.get("sort_order") or 0, r.get("id") or 0))
    items = [_item_out(r) for r in ordered]
    return {
        "items": items,
        "subtotal_annual_yen": sum(
            i["first_year_amount_yen"] or 0 for i in items),
        "once_total_yen": sum(
            i["amount_yen"] for i in items
            if i["item_type"] == "once" and i["is_complete"]),
        "yearly": yearly_totals([dict(r) for r in ordered]),
        "item_types": ITEM_TYPES,
    }


def income_view(conn):
    """現在の年間収入の表示を返す（画面とAPI共通）。"""
    ensure_defaults(conn)
    rows = conn.execute(
        "SELECT * FROM income_items ORDER BY sort_order, id"
    ).fetchall()
    return view_from_rows(rows)


def create_item(conn):
    """任意項目を末尾に追加する（入力途中の空の行）。"""
    ensure_defaults(conn)
    row = conn.execute(
        "SELECT COALESCE(max(sort_order), 0) AS m FROM income_items"
    ).fetchone()
    created = conn.execute(
        "INSERT INTO income_items(kind, name, sort_order)"
        " VALUES ('custom', '', %s) RETURNING *",
        (row["m"] + 1,),
    ).fetchone()
    conn.commit()
    return _item_out(created)


def update_item(conn, item_id, *, name, amount_yen, period,
                item_type, years):
    row = conn.execute(
        "SELECT * FROM income_items WHERE id = %s", (item_id,)
    ).fetchone()
    if row is None:
        raise IncomeItemNotFound(item_id)
    if row["kind"] in FIXED_KINDS:
        fixed_name = FIXED_NAMES[row["kind"]]
        if name != fixed_name or item_type != "periodic" \
                or period != "annual" or years is not None:
            raise IncomeValidationError(
                f"{fixed_name}は項目名と形（定期的・円／年）が"
                "固定です。金額だけを変更してください")
        if amount_yen is None:
            raise IncomeValidationError(
                f"{fixed_name}の金額を入力してください。"
                "無い場合は0円を入れてください")
    imported_at = row["imported_at"]
    if amount_yen != row["amount_yen"]:
        # 手で金額を直したら取り込み時点の表示を消す。
        imported_at = None
    updated = conn.execute(
        "UPDATE income_items SET name = %s, amount_yen = %s,"
        " period = %s, item_type = %s, years = %s,"
        " imported_at = %s WHERE id = %s RETURNING *",
        (name, amount_yen, period, item_type, years,
         imported_at, item_id),
    ).fetchone()
    conn.commit()
    return _item_out(updated)


def delete_item(conn, item_id):
    row = conn.execute(
        "SELECT * FROM income_items WHERE id = %s", (item_id,)
    ).fetchone()
    if row is None:
        raise IncomeItemNotFound(item_id)
    if row["kind"] in FIXED_KINDS:
        raise IncomeItemProtectedError(
            f"{row['name']}は必須項目のため削除できません。"
            "無い場合は0円を入れてください。")
    deleted = conn.execute(
        "DELETE FROM income_items WHERE id = %s RETURNING *",
        (item_id,),
    ).fetchone()
    if deleted is None:
        raise IncomeItemNotFound(item_id)
    conn.commit()
    return _item_out(deleted)


def forecast_values(conn):
    """配当予想・分配金予想の取り込み値を返す（取り込まない）。

    配当は年間配当予想（1株配当（会社予想）×保有株数の合計）
    から税金を引いた手取り額、分配金は投資信託の分配金
    （毎月の額）の合計×12。年間収入予想（KPI）と同じ定義。
    保存済み年間収入の下書きへ取り込むときもこの値だけを使う。
    """
    row = conn.execute(
        "SELECT COALESCE(sum(COALESCE(div.dividend_forecast, 0)"
        " * h.shares), 0) AS total FROM holdings h "
        + dividend_join_sql("h.code")
    ).fetchone()
    tax = get_settings(conn).get("tax_rate", DEFAULT_TAX_RATE)
    dividend = round_half_up(float(row["total"]) * (1 - tax))
    distribution = list_investment_trusts(
        conn)["annual_distribution_yen"]
    return {"dividend_yen": dividend,
            "distribution_yen": distribution}


def import_forecast(conn, kind):
    """配当予想・分配金予想を必須項目へ取り込む。"""
    ensure_defaults(conn)
    values = forecast_values(conn)
    amount = values[f"{kind}_yen"]
    now = datetime.now(JST)
    row = conn.execute(
        "UPDATE income_items SET amount_yen = %s, imported_at = %s"
        " WHERE kind = %s RETURNING *",
        (amount, now, kind),
    ).fetchone()
    if row is None:
        # 必須項目が無い既存DBでは作り直す（最上部に置く）。
        order = FIXED_KINDS.index(kind) + 1
        conn.execute(
            "UPDATE income_items SET sort_order = sort_order + 1"
            " WHERE sort_order >= %s", (order,))
        row = conn.execute(
            "INSERT INTO income_items"
            "(kind, name, amount_yen, period, item_type,"
            " imported_at, sort_order)"
            " VALUES (%s, %s, %s, 'annual', 'periodic', %s, %s)"
            " RETURNING *",
            (kind, FIXED_NAMES[kind], amount, now, order),
        ).fetchone()
    conn.commit()
    return _item_out(row)
