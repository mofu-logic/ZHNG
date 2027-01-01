"""資産項目（/assets）のドメインロジック（Issue #117）。

資産は事実として共通に持ち、FIREケースごとに分けない。ケース作成時
に時点の値を取り込んで固定する前提で、ここでは現在の資産だけを持つ。

属性は運用資産／現金資産／年金資産の3つ。公的年金の金額は残高では
なく65歳時点の受給見込額（円／月）なので、小計・合計に含めない。
年金定期便・ねんきんネットの月額をそのまま入れられる形にする
（Issue #865）。
年金資産の項目は公的年金を除き、残高に加えて掛け金（円／月。
iDeCoが月額のため月額で持つ）を持つ。年金資産で追加した
任意項目も含み、公的年金だけは受給見込額の形で例外とする。
"""
from datetime import datetime

from app.config import JST
from app.core.current_prices import prices_join_sql
from app.core.investment_trusts import investment_trusts_value_yen

CATEGORIES = (
    {"key": "investing", "label": "運用資産",
     "description": "運用して増やす前提の資産"},
    {"key": "cash", "label": "現金資産",
     "description": "運用対象外の資産（買い入れ資金や生活費）"},
    {"key": "pension", "label": "年金資産",
     "description": "時期が来るまで自由にできない資産"},
)
CATEGORY_KEYS = tuple(c["key"] for c in CATEGORIES)

# 金額が残高ではなく月額の見込額で、小計・合計に含めない種別。
MONTHLY_ESTIMATE_KINDS = ("public_pension",)
# 削除できない種別。株と投資信託は評価額の取り込み先
# （Issue #532・#90）。公的年金は国民の義務のため基礎値として
# 必須（無い場合は0円）。確定拠出年金・iDeCoは、消すと種別を
# 復活できない。
PROTECTED_KINDS = ("stock", "public_pension", "dc", "ideco",
                   "investment_trust")

# 初期項目（属性, 種別, 項目名）。初回だけ用意し、削除できる
# 項目は削除しても再表示しない（_INITIALIZED_KEY の有無で判定
# する）。公的年金は年金資産の先頭に置く。
DEFAULT_ITEMS = (
    ("investing", "stock", "株"),
    ("investing", "investment_trust", "投資信託"),
    ("cash", "bank_deposit", "銀行預金"),
    ("cash", "broker_cash", "証券会社預入金"),
    ("pension", "public_pension", "公的年金"),
    ("pension", "dc", "確定拠出年金"),
    ("pension", "ideco", "iDeCo"),
)

_INITIALIZED_KEY = "asset_items_initialized"
_NEW_ITEM_NAME = "新しい項目"


class AssetItemNotFound(Exception):
    """指定した資産項目が無い。"""


class AssetValidationError(Exception):
    """利用者に理由を示して拒否する入力。"""


class AssetItemProtectedError(Exception):
    """削除できない種別の項目を削除しようとした。"""


def has_contribution(category, kind):
    """掛け金（円／月）を持つ項目か。

    年金資産は毎月積み立てる形が一般的なため、年金資産の項目は
    公的年金を除き、追加した任意項目にも持たせる。
    """
    return category == "pension" and kind != "public_pension"


def ensure_defaults(conn):
    """初期項目を初回だけ用意する（削除済みは復活させない）。"""
    row = conn.execute(
        "SELECT value FROM settings WHERE key = %s", (_INITIALIZED_KEY,)
    ).fetchone()
    if row is not None:
        return
    count = conn.execute(
        "SELECT count(*) AS n FROM asset_items").fetchone()["n"]
    if count == 0:
        orders = {}
        for category, kind, name in DEFAULT_ITEMS:
            orders[category] = orders.get(category, 0) + 1
            conn.execute(
                "INSERT INTO asset_items"
                "(category, kind, name, sort_order)"
                " VALUES (%s, %s, %s, %s)",
                (category, kind, name, orders[category]),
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
        "monthly_contribution_yen": row["monthly_contribution_yen"],
        "imported_at": row["imported_at"],
        "deletable": row["kind"] not in PROTECTED_KINDS,
        "has_contribution": has_contribution(
            row["category"], row["kind"]),
    }


def stock_values(conn):
    """保有評価額と投資信託評価額の現在値を返す（取り込まない）。

    保存済み資産の下書きへ取り込むときは、現在の資産を変えずに
    この値だけを使う（Issue #846）。
    """
    return {"stock_value_yen": holdings_value_yen(conn),
            "investment_trust_value_yen":
                investment_trusts_value_yen(conn)}


def view_from_rows(conn, rows):
    """項目行から属性ごとの項目・小計・合計と評価額との差を返す。

    現在の資産と保存済み資産で共通。差は現在の評価額合計から
    項目の金額を引いたもので、項目が無い場合はNone
    （Issue #589・#90・#846）。
    """
    categories = []
    total = 0
    for cat in CATEGORIES:
        items = [_item_out(r) for r in rows if r["category"] == cat["key"]]
        subtotal = sum(
            i["amount_yen"] for i in items
            if i["kind"] not in MONTHLY_ESTIMATE_KINDS
        )
        total += subtotal
        categories.append({**cat, "items": items, "subtotal_yen": subtotal})
    values = stock_values(conn)
    stock = next((r for r in rows if r["kind"] == "stock"), None)
    diff = (None if stock is None
            else values["stock_value_yen"] - stock["amount_yen"])
    trust = next((r for r in rows
                  if r["kind"] == "investment_trust"), None)
    trust_diff = (
        None if trust is None
        else values["investment_trust_value_yen"] - trust["amount_yen"])
    return {"categories": categories, "total_yen": total,
            "stock_value_diff_yen": diff,
            "investment_trust_value_diff_yen": trust_diff, **values}


def asset_view(conn):
    """現在の資産の属性ごとの項目・小計・合計を返す（画面とAPI共通）。"""
    ensure_defaults(conn)
    rows = conn.execute(
        "SELECT * FROM asset_items ORDER BY sort_order, id"
    ).fetchall()
    return view_from_rows(conn, rows)


def create_item(conn, category):
    """属性の最後に項目を追加する（名前は追加後に編集する）。"""
    ensure_defaults(conn)
    row = conn.execute(
        "SELECT COALESCE(max(sort_order), 0) AS m FROM asset_items"
        " WHERE category = %s",
        (category,),
    ).fetchone()
    created = conn.execute(
        "INSERT INTO asset_items(category, kind, name, sort_order)"
        " VALUES (%s, 'custom', %s, %s) RETURNING *",
        (category, _NEW_ITEM_NAME, row["m"] + 1),
    ).fetchone()
    conn.commit()
    return _item_out(created)


def update_item(conn, item_id, *, name, amount_yen,
                monthly_contribution_yen):
    row = conn.execute(
        "SELECT * FROM asset_items WHERE id = %s", (item_id,)
    ).fetchone()
    if row is None:
        raise AssetItemNotFound(item_id)
    if (monthly_contribution_yen is not None
            and not has_contribution(row["category"],
                                      row["kind"])):
        raise AssetValidationError(
            "掛け金は年金資産の項目（公的年金を除く）だけに"
            "設定できます。掛け金を空欄にして保存してください")
    # 手で金額を直したら、取り込んだ値ではなくなるので取り込み
    # 時点の表示を消す。名前だけの編集では残す。
    imported_at = row["imported_at"]
    if amount_yen != row["amount_yen"]:
        imported_at = None
    updated = conn.execute(
        "UPDATE asset_items SET name = %s, amount_yen = %s,"
        " monthly_contribution_yen = %s, imported_at = %s"
        " WHERE id = %s RETURNING *",
        (name, amount_yen, monthly_contribution_yen, imported_at, item_id),
    ).fetchone()
    conn.commit()
    return _item_out(updated)


def _protected_delete_message(row):
    name = row["name"]
    if row["kind"] == "stock":
        return (f"{name}は保有評価額の取り込み先のため削除"
                "できません。保有が無い場合は0円にしてください。")
    if row["kind"] == "investment_trust":
        return (f"{name}は投資信託の評価額の取り込み先のため削除"
                "できません。保有が無い場合は0円にしてください。")
    if row["kind"] == "public_pension":
        return (f"{name}は削除できません。国民の義務のため基礎値"
                "として必須です。無い場合は0円を入れてください。")
    if row["kind"] in ("dc", "ideco"):
        return (f"{name}は削除できません。削除するとこの種別の"
                "項目を復活できません。使わない場合は金額と"
                "掛け金を0円にしてください。")
    return (f"{name}は削除できません。削除するとこの種別の"
            "項目を復活できません。使わない場合は0円を"
            "入れてください。")


def delete_item(conn, item_id):
    row = conn.execute(
        "SELECT * FROM asset_items WHERE id = %s", (item_id,)
    ).fetchone()
    if row is None:
        raise AssetItemNotFound(item_id)
    if row["kind"] in PROTECTED_KINDS:
        raise AssetItemProtectedError(_protected_delete_message(row))
    row = conn.execute(
        "DELETE FROM asset_items WHERE id = %s RETURNING *", (item_id,)
    ).fetchone()
    if row is None:
        # SELECT後に同時削除で消えた場合。404の形に寄せる。
        raise AssetItemNotFound(item_id)
    conn.commit()
    return _item_out(row)


def holdings_value_yen(conn):
    """保有株の評価額合計（最新株価×保有株数、株価未取得は除く）。

    銘柄一覧の保有モードの評価額合計と同じ定義。円未満は四捨五入する。
    """
    row = conn.execute(
        "SELECT COALESCE(sum(l.price * h.shares), 0) AS total"
        " FROM holdings h" + prices_join_sql("h.code", "l")
    ).fetchone()
    return int(float(row["total"]) + 0.5)


def _import_value_into(conn, kind, name, amount, now, after_kind=None):
    """評価額合計を取り込み先の項目へ入れ、取り込み時点を記録する。

    項目が無い場合（削除可だった頃に消えた既存DB）は作り直す。
    after_kind があればその項目の次に、無ければ運用資産の先頭に置く。
    """
    row = conn.execute(
        "SELECT * FROM asset_items WHERE kind = %s"
        " ORDER BY sort_order, id LIMIT 1",
        (kind,),
    ).fetchone()
    if row is not None:
        return conn.execute(
            "UPDATE asset_items SET amount_yen = %s, imported_at = %s"
            " WHERE id = %s RETURNING *",
            (amount, now, row["id"]),
        ).fetchone()
    if after_kind is not None:
        anchor = conn.execute(
            "SELECT sort_order FROM asset_items WHERE kind = %s"
            " ORDER BY sort_order, id LIMIT 1",
            (after_kind,),
        ).fetchone()
    else:
        anchor = None
    if anchor is not None:
        sort_order = anchor["sort_order"] + 1
        conn.execute(
            "UPDATE asset_items SET sort_order = sort_order + 1"
            " WHERE category = 'investing' AND sort_order >= %s",
            (sort_order,),
        )
    else:
        first = conn.execute(
            "SELECT COALESCE(min(sort_order), 1) AS m FROM asset_items"
            " WHERE category = 'investing'"
        ).fetchone()
        sort_order = first["m"] - 1
    return conn.execute(
        "INSERT INTO asset_items"
        "(category, kind, name, amount_yen, imported_at, sort_order)"
        " VALUES ('investing', %s, %s, %s, %s, %s) RETURNING *",
        (kind, name, amount, now, sort_order),
    ).fetchone()


def import_stock_value(conn):
    """保有評価額と投資信託の評価額を「株」「投資信託」へ取り込む。

    同じボタンで両方を取り込み、取り込み時点を記録する
    （Issue #90）。戻り値は「株」の項目（従来の形）。
    """
    ensure_defaults(conn)
    now = datetime.now(JST)
    row = _import_value_into(
        conn, "stock", "株", holdings_value_yen(conn), now)
    _import_value_into(
        conn, "investment_trust", "投資信託",
        investment_trusts_value_yen(conn), now, after_kind="stock")
    conn.commit()
    return _item_out(row)
