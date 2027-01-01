"""銘柄の判断（stock_judgments）のサービス層。

方針（policy）の正はこのテーブルの1列だけである（Issue #582）。
購入候補の編集・買い注文の追加で方針が変わったときも、ここへ
反映する（set_stock_policy）。候補のメモ・希望購入価格・
判断更新日も銘柄への判断の事実としてここに持ち、candidates は
検討中という状態と優先度だけを持つ（Issue #624）。候補削除は
状態変更に徹し、判断の記録は消えない。

#114 で配当・優待マスタ（dividend_benefits）から判断列を分離した
際に benefits 節へ置いた判断の読み書きを、関心事を分けるため
独立モジュールへ切り出した（純粋な移動、振る舞いは変えない）。

db.py と config.py にのみ依存する services.py の方針を引き継ぎ、
このモジュールは他のサービス層モジュールに依存しない（循環
import を作らない）。関数は接続済みの conn を受け取り、
呼び出し側がコミットする。
"""

from datetime import datetime

from app.config import JST

# ------------------------------------------------------------- judgments

# 入力として受け付ける項目。judgment_on は入力では受け付けず、
# policy／judgment_note／funding_target のいずれかが実際に
# 変わったときに内部で当日（JST）へ自動設定する列として扱う。
JUDGMENT_FIELDS = (
    "judgment_note", "policy", "funding_target",
)

# 方針の語彙（この並びを正とする。DESIGN.md 方針チェックボックス）。
POLICY_PARTS = ("値上り", "配当", "優待")


def normalize_policy(policy):
    """方針の旧表記「値上がり」を新表記「値上り」に正規化する（#1017）。

    保存済みフィルタ（Cookie）・旧 CSV・旧表記の API 入力でも
    壊れないよう、入口で受けた方針はここを通してから扱う。
    複合値（値上がり・配当 等）も部分文字列置換で新表記になる。
    None はそのまま返す。
    """
    if policy is None:
        return None
    return policy.replace("値上がり", "値上り")


def get_stock_judgment(conn, code):
    """One stock judgment row (or None when there is no row yet)."""
    return conn.execute(
        "SELECT code, judgment_on, judgment_note, policy, funding_target,"
        " memo, target_price, judgment_updated_on"
        " FROM stock_judgments WHERE code = %s",
        (code,),
    ).fetchone()


def _advance_candidate_judgment_date(conn, code, today):
    """候補銘柄なら判断更新日を進める。

    方針は銘柄に対して1つ（Issue #582）なので、どの画面で
    方針を変えても購入候補画面経由と同じく判断更新日が進む
    ようにする。候補でなければ進めない（現行の見え方を保つ。
    判断更新日は購入候補の判断の更新を表す日付であり、候補で
    ない銘柄の方針変更で進むと再登録時に理由の分からない
    日付が出るため）。
    """
    conn.execute(
        "UPDATE stock_judgments SET judgment_updated_on = %s"
        " WHERE code = %s"
        " AND EXISTS (SELECT 1 FROM candidates WHERE code = %s)",
        (today, code, code),
    )


def _field_changed(key, current, new):
    """保存値と新しい値が実際に異なるか（判断日の更新判定）。

    テキストは空文字を None と同値、funding_target は None を
    False と同値として比べる。
    """
    if key == "funding_target":
        return bool(current) != bool(new)
    return (current or None) != (new or None)


def upsert_stock_judgment(conn, code, **fields):
    """Create or partially update the judgment for a stock (#114).

    Only the fields present in `fields` are written: omitted fields
    keep their stored value, a field explicitly set to None is
    cleared. judgment_on is set to today (JST) only when one of the
    input fields actually changes. Returns False when the code is
    not in the stock master (the caller turns that into a 404).
    """
    stock = conn.execute(
        "SELECT 1 FROM stocks WHERE code = %s", (code,)
    ).fetchone()
    if stock is None:
        return False
    fields = {k: v for k, v in fields.items() if k in JUDGMENT_FIELDS}
    if "policy" in fields:
        fields["policy"] = normalize_policy(fields["policy"])
    if not fields:
        conn.execute(
            "INSERT INTO stock_judgments(code) VALUES (%s)"
            " ON CONFLICT(code) DO NOTHING",
            (code,),
        )
        return True
    current = get_stock_judgment(conn, code)
    changed = [
        k for k, v in fields.items()
        if _field_changed(k, current[k] if current else None, v)
    ]
    today = datetime.now(JST).date()
    if changed:
        fields["judgment_on"] = today
    cols = list(fields)
    conn.execute(
        f"INSERT INTO stock_judgments(code, {', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * (len(cols) + 1))})"
        " ON CONFLICT(code) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols),
        (code, *fields.values()),
    )
    if "policy" in changed:
        _advance_candidate_judgment_date(conn, code, today)
    return True


def set_stock_policy(conn, code, policy):
    """銘柄の方針を設定する（Issue #582）。

    空文字は未設定（None）として扱う。実際に変わったときだけ
    judgment_on を当日（JST）へ進め、候補銘柄なら判断更新日も
    進める。変わったかどうかを返す。
    銘柄マスタの有無は問わない（購入候補・買い履歴だけの銘柄
    でも方針を持てるようにするため）。
    """
    policy = normalize_policy(policy) or None
    current = get_stock_judgment(conn, code)
    if current is None and policy is None:
        return False
    if current is not None and (current["policy"] or None) == policy:
        return False
    today = datetime.now(JST).date()
    conn.execute(
        "INSERT INTO stock_judgments(code, policy, judgment_on)"
        " VALUES (%s, %s, %s)"
        " ON CONFLICT(code) DO UPDATE SET"
        " policy = EXCLUDED.policy, judgment_on = EXCLUDED.judgment_on",
        (code, policy, today),
    )
    _advance_candidate_judgment_date(conn, code, today)
    return True
