"""費用項目（/expenses）のドメインロジック（Issue #117）。

費用の基礎値は資産（ADR 018）と同様に事実として共通に持ち、
FIREケースごとに分けない。ケース側では上昇率や年次上書きを
持つ前提で、ここでは現在の基礎値だけを持つ。

分類は生活費・住居費・個別費用・税・社会保険の3つ
（Issue #822、#854）。生活費と税・社会保険は金額と単位
（円／月・円／年）を持ち、合計は年額換算（月額項目は12倍）
で出す。住居費・個別費用は時期によってかかり方が変わるため、
タイプ（定期的／期間限定／将来開始／一度だけ）・年数・金額・
毎月／毎年をレコードに持ち、合計には1年目にかかる金額だけを
含める（平均は使わない）。年数の基準（〇年目／〇歳／西暦）は
この画面では持たず、グラフ表示画面の設定値として扱う。
入力途中の行は空欄を未設定（NULL）のまま残し、必須入力が
そろうまでは小計・合計・グラフ計算に含めない。
"""

CATEGORIES = (
    {"key": "living_expenses", "label": "生活費",
     "description": "日常生活にかかる費用の基礎値"},
    {"key": "housing_individual", "label": "住居費・個別費用",
     "description": "住居費と、時期によってかかり方が変わる"
                    "個別費用の基礎値"},
    {"key": "tax_social_insurance", "label": "税・社会保険",
     "description": "税金と社会保険料の基礎値"},
)
CATEGORY_KEYS = tuple(c["key"] for c in CATEGORIES)
HOUSING_CATEGORY = "housing_individual"

PERIOD_LABELS = {"monthly": "円／月", "annual": "円／年"}

# 住居費・個別費用のタイプ。並び順と名前はモックで確定。
ITEM_TYPES = (
    {"key": "periodic", "label": "定期的"},
    {"key": "until", "label": "期間限定"},
    {"key": "from", "label": "将来開始"},
    {"key": "once", "label": "一度だけ"},
)
ITEM_TYPE_LABELS = {t["key"]: t["label"] for t in ITEM_TYPES}
# 「毎月／毎年」の選択が要るタイプ（繰り返しかかるもの）。
_PERIOD_TYPES = ("until", "from")

# 初期項目（分類, 種別, 項目名, 単位）。初回だけ用意し、削除しても
# 再表示しない（_INITIALIZED_KEY の有無で判定する）。
DEFAULT_ITEMS = (
    ("tax_social_insurance", "pension_premium", "年金保険料", "monthly"),
    ("tax_social_insurance", "additional_pension", "付加年金", "monthly"),
    ("tax_social_insurance", "health_insurance", "健康保険", "annual"),
    ("tax_social_insurance", "resident_tax", "住民税", "annual"),
    ("tax_social_insurance", "income_tax", "所得税", "annual"),
)

_INITIALIZED_KEY = "expense_items_initialized"
_NEW_ITEM_NAME = "新しい項目"
# 追加項目の単位の初期値は分類ごと（生活費は円／月、税・社会保険は
# 円／年。Issue #822）。追加後に年額・月額を選べる。住居費・
# 個別費用は追加直後すべて空で、単位の初期値を持たない（#854）。
_NEW_ITEM_PERIODS = {
    "living_expenses": "monthly",
    "tax_social_insurance": "annual",
}


class ExpenseItemNotFound(Exception):
    """指定した費用項目が無い。"""


class ExpenseValidationError(Exception):
    """利用者に理由を示して拒否する入力。"""


def _annual_amount(amount_yen, period):
    return amount_yen * 12 if period == "monthly" else amount_yen


def _is_complete(row):
    """必須入力がそろっているか（住居費・個別費用以外は常に真）。"""
    if row["category"] != HOUSING_CATEGORY:
        return True
    if row["item_type"] is None or row["years"] is None \
            or row["amount_yen"] is None:
        return False
    if row["item_type"] in _PERIOD_TYPES and row["period"] is None:
        return False
    return True


def _first_year_amount(row):
    """開始時（1年目）にかかる年額。かからない・未完成は None。

    平均（定期的の金額÷年数）は使わない。定期的は間隔どおりに
    置くため、1年に一度だけ1年目にかかる。将来開始は1年目以降
    のときだけ1年目にかかる。一度だけは含めない。
    """
    if row["category"] != HOUSING_CATEGORY:
        return _annual_amount(row["amount_yen"], row["period"])
    if not _is_complete(row):
        return None
    if row["item_type"] == "periodic":
        return row["amount_yen"] if row["years"] == 1 else None
    if row["item_type"] == "once":
        return None
    if row["item_type"] == "from" and row["years"] > 1:
        return None
    # 期間限定（1年目を含む）と1年目以降の将来開始
    return _annual_amount(row["amount_yen"], row["period"])


def _once_amount(row):
    """「一度だけ」の別合計に含める金額。未完成行は含めない。"""
    if row["category"] == HOUSING_CATEGORY \
            and row["item_type"] == "once" and _is_complete(row):
        return row["amount_yen"]
    return 0


def ensure_defaults(conn):
    """初期項目を初回だけ用意する（削除済みは復活させない）。"""
    row = conn.execute(
        "SELECT value FROM settings WHERE key = %s", (_INITIALIZED_KEY,)
    ).fetchone()
    if row is not None:
        return
    count = conn.execute(
        "SELECT count(*) AS n FROM expense_items").fetchone()["n"]
    if count == 0:
        orders = {}
        for category, kind, name, period in DEFAULT_ITEMS:
            orders[category] = orders.get(category, 0) + 1
            conn.execute(
                "INSERT INTO expense_items"
                "(category, kind, name, amount_yen, period, sort_order)"
                " VALUES (%s, %s, %s, 0, %s, %s)",
                (category, kind, name, period, orders[category]),
            )
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (%s, '1')"
        " ON CONFLICT(key) DO NOTHING",
        (_INITIALIZED_KEY,),
    )
    conn.commit()


def _item_out(row):
    first_year = _first_year_amount(row)
    return {
        "id": row["id"],
        "category": row["category"],
        "kind": row["kind"],
        "name": row["name"],
        "amount_yen": row["amount_yen"],
        "period": row["period"],
        "period_label": PERIOD_LABELS.get(row["period"]),
        "item_type": row["item_type"],
        "item_type_label": ITEM_TYPE_LABELS.get(row["item_type"]),
        "years": row["years"],
        "is_complete": _is_complete(row),
        # 開始時（1年目）の年額。住居費・個別費用で初年度に
        # かからない・未完成の行は None（画面では「―」）。
        "first_year_amount_yen": first_year,
        "annual_amount_yen": first_year,
        # 単位（年額・月額）を選べるのは追加項目だけ。初期項目の
        # 単位は仕様で決まっている。
        "period_editable": row["kind"] == "custom",
    }


def category_view_from_rows(category_key, rows):
    """1分類分の表示（項目・小計・一度だけの別合計）を組み立てる。

    現在の費用と保存済み費用（#856）で共通に使う。rows の各行は
    expense_items と同じ列（id・category・kind・name・amount_yen・
    period・item_type・years）を持つこと。
    """
    cat = next(c for c in CATEGORIES if c["key"] == category_key)
    items = [_item_out(r) for r in rows]
    return {**cat, "items": items,
            "subtotal_annual_yen": sum(
                i["first_year_amount_yen"] or 0 for i in items),
            "once_total_yen": sum(_once_amount(r) for r in rows)}


def expense_view(conn):
    """分類ごとの項目・小計と合計（1年目の金額）を返す。"""
    ensure_defaults(conn)
    rows = conn.execute(
        "SELECT * FROM expense_items ORDER BY sort_order, id"
    ).fetchall()
    categories = [
        category_view_from_rows(
            cat["key"],
            [r for r in rows if r["category"] == cat["key"]])
        for cat in CATEGORIES
    ]
    return {"categories": categories,
            "total_annual_yen": sum(
                c["subtotal_annual_yen"] for c in categories),
            "item_types": ITEM_TYPES}


def create_item(conn, category):
    """分類の最後に項目を追加する（名前と単位は追加後に編集する）。

    住居費・個別費用は項目名・タイプ・内容とも空の行を作る
    （入力途中の行として残す。Issue #854）。
    """
    ensure_defaults(conn)
    row = conn.execute(
        "SELECT COALESCE(max(sort_order), 0) AS m FROM expense_items"
        " WHERE category = %s",
        (category,),
    ).fetchone()
    if category == HOUSING_CATEGORY:
        created = conn.execute(
            "INSERT INTO expense_items"
            "(category, kind, name, sort_order)"
            " VALUES (%s, 'custom', '', %s) RETURNING *",
            (category, row["m"] + 1),
        ).fetchone()
    else:
        created = conn.execute(
            "INSERT INTO expense_items"
            "(category, kind, name, amount_yen, period, sort_order)"
            " VALUES (%s, 'custom', %s, 0, %s, %s) RETURNING *",
            (category, _NEW_ITEM_NAME, _NEW_ITEM_PERIODS[category],
             row["m"] + 1),
        ).fetchone()
    conn.commit()
    return _item_out(created)


def update_item(conn, item_id, *, name, amount_yen, period,
                item_type=None, years=None):
    row = conn.execute(
        "SELECT * FROM expense_items WHERE id = %s", (item_id,)
    ).fetchone()
    if row is None:
        raise ExpenseItemNotFound(item_id)
    if row["category"] == HOUSING_CATEGORY:
        # 入力途中の空欄は未設定としてそのまま残す。タイプを
        # 切り替えても金額・年数・毎月／毎年は保持する。
        updated = conn.execute(
            "UPDATE expense_items SET name = %s, amount_yen = %s,"
            " period = %s, item_type = %s, years = %s"
            " WHERE id = %s RETURNING *",
            (name, amount_yen, period, item_type, years, item_id),
        ).fetchone()
    else:
        if not name or amount_yen is None or period is None:
            raise ExpenseValidationError(
                "項目名・金額・単位を入力してください")
        if item_type is not None or years is not None:
            raise ExpenseValidationError(
                "この分類の項目にタイプ・年数は設定できません")
        if period != row["period"] and row["kind"] != "custom":
            raise ExpenseValidationError(
                f"{row['name']}の単位は"
                f"{PERIOD_LABELS[row['period']]}で固定です。"
                "単位を変えたい場合は項目を削除して、追加項目として"
                "作り直してください")
        updated = conn.execute(
            "UPDATE expense_items SET name = %s, amount_yen = %s,"
            " period = %s WHERE id = %s RETURNING *",
            (name, amount_yen, period, item_id),
        ).fetchone()
    conn.commit()
    return _item_out(updated)


def delete_item(conn, item_id):
    row = conn.execute(
        "SELECT * FROM expense_items WHERE id = %s", (item_id,)
    ).fetchone()
    if row is None:
        raise ExpenseItemNotFound(item_id)
    row = conn.execute(
        "DELETE FROM expense_items WHERE id = %s RETURNING *", (item_id,)
    ).fetchone()
    if row is None:
        # SELECT後に同時削除で消えた場合。404の形に寄せる。
        raise ExpenseItemNotFound(item_id)
    conn.commit()
    return _item_out(row)
