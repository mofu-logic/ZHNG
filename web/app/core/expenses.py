"""費用項目（/expenses）のドメインロジック（Issue #117）。

費用の基礎値は資産（ADR 018）と同様に事実として共通に持ち、
FIREケースごとに分けない。ケース側では上昇率や年次上書きを
持つ前提で、ここでは現在の基礎値だけを持つ。

分類ごとに枠を分ける形とし、生活費と税・社会保険を持つ
（Issue #822。住居費は生活費に含めず、別分類を後で足す）。
合計は年額換算（月額項目は12倍）で出す。年金保険料の区分は
持たず金額だけ。生活費は固定項目を持たず、空から任意項目を
足す形とし、全行が削除でき全行で単位を選べる。
"""

CATEGORIES = (
    {"key": "living_expenses", "label": "生活費",
     "description": "日常生活にかかる費用の基礎値"},
    {"key": "tax_social_insurance", "label": "税・社会保険",
     "description": "税金と社会保険料の基礎値"},
)
CATEGORY_KEYS = tuple(c["key"] for c in CATEGORIES)

PERIOD_LABELS = {"monthly": "円／月", "annual": "円／年"}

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
# 円／年。Issue #822）。追加後に年額・月額を選べる。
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
                "(category, kind, name, period, sort_order)"
                " VALUES (%s, %s, %s, %s, %s)",
                (category, kind, name, period, orders[category]),
            )
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (%s, '1')"
        " ON CONFLICT(key) DO NOTHING",
        (_INITIALIZED_KEY,),
    )
    conn.commit()


def _item_out(row):
    return {
        "id": row["id"],
        "category": row["category"],
        "kind": row["kind"],
        "name": row["name"],
        "amount_yen": row["amount_yen"],
        "period": row["period"],
        "period_label": PERIOD_LABELS[row["period"]],
        "annual_amount_yen": _annual_amount(
            row["amount_yen"], row["period"]),
        # 単位（年額・月額）を選べるのは追加項目だけ。初期項目の
        # 単位は仕様で決まっている。
        "period_editable": row["kind"] == "custom",
    }


def expense_view(conn):
    """分類ごとの項目・小計（年額換算）と合計を返す。"""
    ensure_defaults(conn)
    rows = conn.execute(
        "SELECT * FROM expense_items ORDER BY sort_order, id"
    ).fetchall()
    categories = []
    total = 0
    for cat in CATEGORIES:
        items = [_item_out(r) for r in rows if r["category"] == cat["key"]]
        subtotal = sum(i["annual_amount_yen"] for i in items)
        total += subtotal
        categories.append(
            {**cat, "items": items, "subtotal_annual_yen": subtotal})
    return {"categories": categories, "total_annual_yen": total}


def create_item(conn, category):
    """分類の最後に項目を追加する（名前と単位は追加後に編集する）。"""
    ensure_defaults(conn)
    row = conn.execute(
        "SELECT COALESCE(max(sort_order), 0) AS m FROM expense_items"
        " WHERE category = %s",
        (category,),
    ).fetchone()
    created = conn.execute(
        "INSERT INTO expense_items"
        "(category, kind, name, period, sort_order)"
        " VALUES (%s, 'custom', %s, %s, %s) RETURNING *",
        (category, _NEW_ITEM_NAME, _NEW_ITEM_PERIODS[category],
         row["m"] + 1),
    ).fetchone()
    conn.commit()
    return _item_out(created)


def update_item(conn, item_id, *, name, amount_yen, period):
    row = conn.execute(
        "SELECT * FROM expense_items WHERE id = %s", (item_id,)
    ).fetchone()
    if row is None:
        raise ExpenseItemNotFound(item_id)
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
