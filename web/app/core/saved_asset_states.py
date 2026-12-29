"""名前をつけて保存した資産状態（Issue #846）。

任意の資産状態を、名前・保存日時と項目一覧（分類・種別・項目名・
金額・掛け金・並び順）の丸ごと複製として持つ。対象日は持たず、
保存日時は内部の記録として自動で残す（のちのグラフ描画で使う
表示項目は別途検討）。取り込み時点は持ち込まない。合計・小計は
項目から導出し、現在の資産（asset_items）とは独立に置く。
"""
from app.core.assets import (
    PROTECTED_KINDS,
    AssetValidationError,
    asset_view,
    has_contribution,
    view_from_rows,
)

# リストボックスの先頭項目の名前。同じ名前では保存できない。
CURRENT_ASSET_NAME = "現在の資産"

# 種別ごとの分類。custom（任意追加）だけ分類を選べる。
_KIND_CATEGORIES = {
    "stock": "investing",
    "investment_trust": "investing",
    "bank_deposit": "cash",
    "broker_cash": "cash",
    "public_pension": "pension",
    "dc": "pension",
    "ideco": "pension",
    "custom": None,
}
_PROTECTED_LABELS = {
    "stock": "株",
    "investment_trust": "投資信託",
    "public_pension": "公的年金",
    "dc": "確定拠出年金",
    "ideco": "iDeCo",
}


class SavedAssetStateNotFound(Exception):
    """指定した保存済み資産が無い。"""


class SavedAssetStateDuplicateError(Exception):
    """同じ名前の保存済み資産が既にある。"""


def _duplicate_message(name):
    return (f"「{name}」は既にあります。同じ名前では保存できません。"
            "別の名前を入力してください。")


def _validate_items(items):
    """保存する項目一覧を検証し、正規化した一覧を返す。

    削除不可の種別は保存済み状態でも欠かせない（消すと種別を
    復活できないため）。掛け金は年金資産の項目（公的年金を除く）
    だけに設定でき、未設定は0円として持つ。
    """
    counts = {}
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    for kind in PROTECTED_KINDS:
        if counts.get(kind, 0) == 0:
            raise AssetValidationError(
                f"「{_PROTECTED_LABELS[kind]}」がありません。"
                "削除できない項目は保存済み状態にも必要です。"
                "画面を再読み込みして、もう一度保存してください")
        if counts[kind] > 1:
            raise AssetValidationError(
                f"「{_PROTECTED_LABELS[kind]}」が複数あります。"
                "画面を再読み込みして、もう一度保存してください")
    normalized = []
    for item in items:
        kind = item["kind"]
        if kind not in _KIND_CATEGORIES:
            raise AssetValidationError(
                "項目の種別が正しくありません。"
                "画面を再読み込みして、もう一度保存してください")
        expected = _KIND_CATEGORIES[kind]
        if expected is not None and item["category"] != expected:
            raise AssetValidationError(
                f"「{item['name']}」の分類が正しくありません。"
                "画面を再読み込みして、もう一度保存してください")
        contribution = item["monthly_contribution_yen"]
        if has_contribution(item["category"], kind):
            if contribution is None:
                contribution = 0
        elif contribution is not None:
            raise AssetValidationError(
                "掛け金は年金資産の項目（公的年金を除く）だけに"
                "設定できます。掛け金を空欄にして保存してください")
        normalized.append({**item,
                           "monthly_contribution_yen": contribution})
    return normalized


def _insert_items(conn, state_id, items):
    orders = {}
    for item in items:
        category = item["category"]
        orders[category] = orders.get(category, 0) + 1
        conn.execute(
            "INSERT INTO saved_asset_state_items"
            "(state_id, category, kind, name, amount_yen,"
            " monthly_contribution_yen, sort_order)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (state_id, category, item["kind"], item["name"],
             item["amount_yen"], item["monthly_contribution_yen"],
             orders[category]),
        )


def list_saved_states(conn):
    """保存済み資産の一覧（名前と保存日時）を保存した順に返す。"""
    rows = conn.execute(
        "SELECT id, name, saved_at FROM saved_asset_states ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


def saved_state_view(conn, state_id):
    """保存済み資産の表示（現在の資産と同じ形＋現在の合計）を返す。"""
    state = conn.execute(
        "SELECT id, name, saved_at FROM saved_asset_states"
        " WHERE id = %s",
        (state_id,),
    ).fetchone()
    if state is None:
        raise SavedAssetStateNotFound(state_id)
    rows = conn.execute(
        "SELECT id, category, kind, name, amount_yen,"
        " monthly_contribution_yen, NULL AS imported_at"
        " FROM saved_asset_state_items WHERE state_id = %s"
        " ORDER BY sort_order, id",
        (state_id,),
    ).fetchall()
    view = view_from_rows(conn, rows)
    return {**view, "id": state["id"], "name": state["name"],
            "saved_at": state["saved_at"],
            "current_total_yen": asset_view(conn)["total_yen"]}


def create_saved_state(conn, name, items):
    """表示中の資産状態を新しい名前で保存する。"""
    if name == CURRENT_ASSET_NAME:
        raise SavedAssetStateDuplicateError(_duplicate_message(name))
    normalized = _validate_items(items)
    state = conn.execute(
        "INSERT INTO saved_asset_states(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING RETURNING id",
        (name,),
    ).fetchone()
    if state is None:
        conn.rollback()
        raise SavedAssetStateDuplicateError(_duplicate_message(name))
    _insert_items(conn, state["id"], normalized)
    conn.commit()
    return saved_state_view(conn, state["id"])


def overwrite_saved_state(conn, state_id, items):
    """保存済み資産の項目一覧を下書きの内容で置き換える。"""
    normalized = _validate_items(items)
    state = conn.execute(
        "UPDATE saved_asset_states SET saved_at = now()"
        " WHERE id = %s RETURNING id",
        (state_id,),
    ).fetchone()
    if state is None:
        conn.rollback()
        raise SavedAssetStateNotFound(state_id)
    conn.execute(
        "DELETE FROM saved_asset_state_items WHERE state_id = %s",
        (state_id,),
    )
    _insert_items(conn, state_id, normalized)
    conn.commit()
    return saved_state_view(conn, state_id)


def delete_saved_state(conn, state_id):
    """保存済み資産を削除する（項目も一緒に消える）。"""
    state = conn.execute(
        "DELETE FROM saved_asset_states WHERE id = %s"
        " RETURNING id, name, saved_at",
        (state_id,),
    ).fetchone()
    if state is None:
        raise SavedAssetStateNotFound(state_id)
    conn.commit()
    return dict(state)
