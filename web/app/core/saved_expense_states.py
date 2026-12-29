"""名前をつけて保存した費用（分類ごと、Issue #856）。

生活費／住居費・個別費用／税・社会保険の各分類で独立に、
名前・保存日時と項目一覧（種別・項目名・金額・単位・タイプ・
年数・並び順）の丸ごと複製として持つ。分類は保存済み状態の
レコードに持ち、組み合わせを選んでグラフ描画の元にできる形に
する。対象日は持たず、保存日時は内部の記録として自動で残す。
合計・小計は項目から導出し、現在の費用（expense_items）とは
独立に置く。保存名の重複は分類の中でだけ不可とする。

完成した行だけ保存できる。未完成行（項目名・タイプ・年数・
金額・毎月／毎年の不足）は拒否する。必須項目の縛りは入れず、
無い項目がある状態や項目が1つも無い状態でも保存できる
（対象の見極めは種別・分類で行う）。
"""
from app.core.expenses import (
    CATEGORIES,
    DEFAULT_ITEMS,
    HOUSING_CATEGORY,
    ExpenseValidationError,
    category_view_from_rows,
)

_CATEGORY_LABELS = {c["key"]: c["label"] for c in CATEGORIES}
# 初期項目の種別ごとの分類・項目名・固定の単位。
_DEFAULT_KINDS = {
    kind: {"category": category, "name": name, "period": period}
    for category, kind, name, period in DEFAULT_ITEMS
}
# 「毎月／毎年」の選択が要るタイプ（繰り返しかかるもの）。
_PERIOD_TYPES = ("until", "from")


class SavedExpenseStateNotFound(Exception):
    """指定した保存済み費用が無い。"""


class SavedExpenseStateDuplicateError(Exception):
    """同じ分類に同じ名前の保存済み費用が既にある。"""


def current_name(category):
    """リストボックスの先頭項目の名前。同じ名前では保存できない。"""
    return f"現在の{_CATEGORY_LABELS[category]}"


def _duplicate_message(name):
    return (f"「{name}」は既にあります。同じ名前では保存できません。"
            "別の名前を入力してください。")


def _is_complete(category, item):
    if not item["name"].strip():
        return False
    if category == HOUSING_CATEGORY:
        if item["item_type"] is None or item["years"] is None \
                or item["amount_yen"] is None:
            return False
        if item["item_type"] in _PERIOD_TYPES \
                and item["period"] is None:
            return False
        return True
    return item["amount_yen"] is not None and item["period"] is not None


def _validate_items(category, items):
    """保存する項目一覧を検証する（必須項目の縛りは入れない）。"""
    counts = {}
    for item in items:
        if item["kind"] != "custom":
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    for kind, count in counts.items():
        if count > 1 and kind in _DEFAULT_KINDS:
            raise ExpenseValidationError(
                f"「{_DEFAULT_KINDS[kind]['name']}」が複数あります。"
                "画面を再読み込みして、もう一度保存してください")
    for item in items:
        kind = item["kind"]
        if kind != "custom":
            default = _DEFAULT_KINDS.get(kind)
            if default is None or default["category"] != category:
                raise ExpenseValidationError(
                    "項目の種別が正しくありません。"
                    "画面を再読み込みして、もう一度保存してください")
            if item["period"] != default["period"]:
                raise ExpenseValidationError(
                    f"「{default['name']}」の単位が正しくありません。"
                    "画面を再読み込みして、もう一度保存してください")
        if category != HOUSING_CATEGORY and (
                item["item_type"] is not None
                or item["years"] is not None):
            raise ExpenseValidationError(
                "この分類の項目にタイプ・年数は設定できません")
        if not _is_complete(category, item):
            raise ExpenseValidationError(
                "入力が終わっていない項目があります。"
                "入力を終わらせるか、項目を削除してから"
                "保存してください")


def _insert_items(conn, state_id, items):
    for order, item in enumerate(items, start=1):
        conn.execute(
            "INSERT INTO saved_expense_state_items"
            "(state_id, kind, name, amount_yen, period, item_type,"
            " years, sort_order)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (state_id, item["kind"], item["name"], item["amount_yen"],
             item["period"], item["item_type"], item["years"], order),
        )


def list_saved_states(conn, category=None):
    """保存済み費用の一覧を保存した順に返す（分類で絞れる）。"""
    if category is None:
        rows = conn.execute(
            "SELECT id, category, name, saved_at"
            " FROM saved_expense_states ORDER BY id"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, category, name, saved_at"
            " FROM saved_expense_states WHERE category = %s"
            " ORDER BY id",
            (category,),
        ).fetchall()
    return [dict(row) for row in rows]


def saved_state_view(conn, state_id):
    """保存済み費用の表示（その分類の項目・小計）を返す。"""
    state = conn.execute(
        "SELECT id, category, name, saved_at"
        " FROM saved_expense_states WHERE id = %s",
        (state_id,),
    ).fetchone()
    if state is None:
        raise SavedExpenseStateNotFound(state_id)
    rows = conn.execute(
        "SELECT id, %s AS category, kind, name, amount_yen, period,"
        " item_type, years FROM saved_expense_state_items"
        " WHERE state_id = %s ORDER BY sort_order, id",
        (state["category"], state_id),
    ).fetchall()
    view = category_view_from_rows(state["category"], rows)
    return {"id": state["id"], "category": state["category"],
            "name": state["name"], "saved_at": state["saved_at"],
            "items": view["items"],
            "subtotal_annual_yen": view["subtotal_annual_yen"],
            "once_total_yen": view["once_total_yen"]}


def create_saved_state(conn, category, name, items):
    """表示中の分類の費用を新しい名前で保存する。"""
    if name == current_name(category):
        raise SavedExpenseStateDuplicateError(_duplicate_message(name))
    _validate_items(category, items)
    state = conn.execute(
        "INSERT INTO saved_expense_states(category, name)"
        " VALUES (%s, %s)"
        " ON CONFLICT(category, name) DO NOTHING RETURNING id",
        (category, name),
    ).fetchone()
    if state is None:
        conn.rollback()
        raise SavedExpenseStateDuplicateError(_duplicate_message(name))
    _insert_items(conn, state["id"], items)
    conn.commit()
    return saved_state_view(conn, state["id"])


def overwrite_saved_state(conn, state_id, items):
    """保存済み費用の項目一覧を下書きの内容で置き換える。"""
    state = conn.execute(
        "SELECT category FROM saved_expense_states WHERE id = %s",
        (state_id,),
    ).fetchone()
    if state is None:
        raise SavedExpenseStateNotFound(state_id)
    _validate_items(state["category"], items)
    updated = conn.execute(
        "UPDATE saved_expense_states SET saved_at = now()"
        " WHERE id = %s RETURNING id",
        (state_id,),
    ).fetchone()
    if updated is None:
        # SELECT後に同時削除で消えた場合。404の形に寄せる。
        conn.rollback()
        raise SavedExpenseStateNotFound(state_id)
    conn.execute(
        "DELETE FROM saved_expense_state_items WHERE state_id = %s",
        (state_id,),
    )
    _insert_items(conn, state_id, items)
    conn.commit()
    return saved_state_view(conn, state_id)


def delete_saved_state(conn, state_id):
    """保存済み費用を削除する（項目も一緒に消える）。"""
    state = conn.execute(
        "DELETE FROM saved_expense_states WHERE id = %s"
        " RETURNING id, category, name, saved_at",
        (state_id,),
    ).fetchone()
    if state is None:
        raise SavedExpenseStateNotFound(state_id)
    conn.commit()
    return dict(state)
