"""名前をつけて保存した年間収入（Issue #1008）。

資産の名前付き保存とは分けて、収入だけ独立に持つ（費用と
税金画面の分類ごとの保存と同じ形）。名前・保存日時と項目一覧
（種別・項目名・金額・毎月／毎年・タイプ・年数・並び順）の
丸ごと複製として持ち、現在の年間収入（income_items）とは
独立に置く。小計・年ごとの合計は項目から導出する。

完成した行だけ保存できる。配当・分配金は必須項目のため、
保存済みにもそれぞれ1つずつ無ければ保存できない（画面では
削除できないため通常はそろっている）。
"""
from app.core.incomes import (
    FIXED_KINDS,
    FIXED_NAMES,
    IncomeValidationError,
    is_complete,
    view_from_rows,
)

CURRENT_INCOME_NAME = "現在の年間収入"


class SavedIncomeStateNotFound(Exception):
    """指定した保存済み年間収入が無い。"""


class SavedIncomeStateDuplicateError(Exception):
    """同じ名前の保存済み年間収入が既にある。"""


def _duplicate_message(name):
    return (f"「{name}」は既にあります。同じ名前では保存できません。"
            "別の名前を入力してください。")


def _validate_items(items):
    counts = {}
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    for kind in FIXED_KINDS:
        if counts.get(kind, 0) != 1:
            raise IncomeValidationError(
                f"必須項目の「{FIXED_NAMES[kind]}」がありません。"
                "画面を再読み込みして、もう一度保存してください")
    for item in items:
        if item["kind"] in FIXED_KINDS:
            if item["name"] != FIXED_NAMES[item["kind"]] \
                    or item["item_type"] != "periodic" \
                    or item["period"] != "annual" \
                    or item["years"] is not None:
                raise IncomeValidationError(
                    f"「{FIXED_NAMES[item['kind']]}」の形が正しく"
                    "ありません。画面を再読み込みして、もう一度"
                    "保存してください")
        if not is_complete(item):
            raise IncomeValidationError(
                "入力が終わっていない項目があります。"
                "入力を終わらせるか、項目を削除してから"
                "保存してください")


def _insert_items(conn, state_id, items):
    for order, item in enumerate(items, start=1):
        conn.execute(
            "INSERT INTO saved_income_state_items"
            "(state_id, kind, name, amount_yen, period, item_type,"
            " years, sort_order)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (state_id, item["kind"], item["name"],
             item["amount_yen"], item["period"], item["item_type"],
             item["years"], order),
        )


def list_saved_states(conn):
    """保存済み年間収入の一覧を保存した順に返す。"""
    rows = conn.execute(
        "SELECT id, name, saved_at FROM saved_income_states"
        " ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


def saved_state_view(conn, state_id):
    """保存済み年間収入の表示（項目・小計・年ごと）を返す。"""
    state = conn.execute(
        "SELECT id, name, saved_at FROM saved_income_states"
        " WHERE id = %s",
        (state_id,),
    ).fetchone()
    if state is None:
        raise SavedIncomeStateNotFound(state_id)
    rows = conn.execute(
        "SELECT id, kind, name, amount_yen, period, item_type,"
        " years, sort_order, NULL AS imported_at"
        " FROM saved_income_state_items"
        " WHERE state_id = %s ORDER BY sort_order, id",
        (state_id,),
    ).fetchall()
    view = view_from_rows(rows)
    return {"id": state["id"], "name": state["name"],
            "saved_at": state["saved_at"], **view}


def create_saved_state(conn, name, items):
    """表示中の年間収入を新しい名前で保存する。"""
    if name == CURRENT_INCOME_NAME:
        raise SavedIncomeStateDuplicateError(
            _duplicate_message(name))
    _validate_items(items)
    state = conn.execute(
        "INSERT INTO saved_income_states(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING RETURNING id",
        (name,),
    ).fetchone()
    if state is None:
        conn.rollback()
        raise SavedIncomeStateDuplicateError(
            _duplicate_message(name))
    _insert_items(conn, state["id"], items)
    conn.commit()
    return saved_state_view(conn, state["id"])


def overwrite_saved_state(conn, state_id, items):
    """保存済み年間収入の項目一覧を下書きの内容で置き換える。"""
    _validate_items(items)
    updated = conn.execute(
        "UPDATE saved_income_states SET saved_at = now()"
        " WHERE id = %s RETURNING id",
        (state_id,),
    ).fetchone()
    if updated is None:
        conn.rollback()
        raise SavedIncomeStateNotFound(state_id)
    conn.execute(
        "DELETE FROM saved_income_state_items WHERE state_id = %s",
        (state_id,),
    )
    _insert_items(conn, state_id, items)
    conn.commit()
    return saved_state_view(conn, state_id)


def delete_saved_state(conn, state_id):
    """保存済み年間収入を削除する（項目も一緒に消える）。"""
    state = conn.execute(
        "DELETE FROM saved_income_states WHERE id = %s"
        " RETURNING id, name, saved_at",
        (state_id,),
    ).fetchone()
    if state is None:
        raise SavedIncomeStateNotFound(state_id)
    conn.commit()
    return dict(state)
