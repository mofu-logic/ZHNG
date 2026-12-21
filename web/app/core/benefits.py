"""配当・優待マスタの優待状態のサービス層と、分割先への入口。

関心事ごとの実体は分割先モジュールに置く（Issue #441）。
- 優待状態（遷移制約・反映・マスタ行の更新／削除）: このモジュール
- 優待メモ（表示・一覧・期限アラート・保存）: benefit_memos.py
- 業種別集計（正規化・内訳・色）: industry.py

従来の app.core.benefits 経由の import（services.py の再エクスポート、
テストの直接 import）はそのまま使えるよう、分割先の名前をここで
再エクスポートする。関数は接続済みの conn を受け取り、呼び出し側が
コミットする。
"""

from app.core.benefit_memos import (
    BENEFIT_MEMO_FIELDS as BENEFIT_MEMO_FIELDS,
    benefit_deadline_alerts as benefit_deadline_alerts,
    benefit_memo_display_dates as benefit_memo_display_dates,
    get_benefit_memo_row as get_benefit_memo_row,
    list_benefit_memo_rows as list_benefit_memo_rows,
    upsert_benefit_memo as upsert_benefit_memo,
)
from app.core.industry import (
    industry_breakdown as industry_breakdown,
    industry_colors as industry_colors,
    industry_shades as industry_shades,
)

__all__ = [
    "BENEFIT_MEMO_FIELDS", "BENEFIT_STATUS_TRANSITIONS",
    "apply_benefit_status_always", "apply_benefit_status_change",
    "benefit_deadline_alerts", "benefit_memo_display_dates",
    "current_benefit_status", "delete_benefit", "get_benefit_memo_row",
    "industry_breakdown", "industry_colors", "industry_shades",
    "list_benefit_memo_rows", "update_benefit", "upsert_benefit_memo",
    "validate_benefit_status_transition",
]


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
    """benefits へステータスを書き込む（行が無ければ作る）。

    メンバー規則 (#583): 優待「あり」の銘柄は配当・優待マスタに
    乗る。マスタ行が無ければここで作り、体感額・内容を編集できる
    ようにする。「なし」「未設定」「廃止」では作らない（廃止は
    「あり」のときに作った行が残る）。
    """
    conn.execute(
        "INSERT INTO benefits(code, benefit_status) VALUES (%s, %s)"
        " ON CONFLICT(code) DO UPDATE SET benefit_status = EXCLUDED.benefit_status",
        (code, new_status),
    )
    if new_status == "あり":
        conn.execute(
            "INSERT INTO dividend_benefits(code) VALUES (%s)"
            " ON CONFLICT(code) DO NOTHING",
            (code,),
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
    benefit_desc / benefit_record_months / benefit_official_url),
    whose source of truth is now the benefits table (#114, #579).
    Fields omitted by the caller keep their stored value; a field
    explicitly set to None is cleared (record months clear to []).
    Judgment fields are not handled here anymore (they live in
    stock_judgments). An empty update only checks that the stock
    exists. A stock without a master row (candidate-only etc.) is
    accepted too, so the detail page can edit benefit facts in
    place (Issue #608): saving "あり" creates the master row via
    the central entry, other statuses save to benefits only.
    Unknown codes return False. Value validation (months range,
    URL scheme) is the API schema's job; here the stored form is
    only normalized.
    """
    fields = {k: v for k, v in fields.items()
              if k in ("benefit_value", "benefit_desc", "benefit_status",
                       "benefit_record_months", "benefit_official_url")}
    if "benefit_record_months" in fields:
        fields["benefit_record_months"] = sorted(
            set(fields["benefit_record_months"] or []))
    if fields.get("benefit_official_url") == "":
        fields["benefit_official_url"] = None
    # 銘柄詳細に出る銘柄（stocks／候補／保有／マスタ／benefits の
    # いずれかに居る）を受け付ける。どれにも居ないコードは未知。
    row = conn.execute(
        "SELECT 1 FROM stocks WHERE code = %s"
        " UNION ALL SELECT 1 FROM candidates WHERE code = %s"
        " UNION ALL SELECT 1 FROM holdings WHERE code = %s"
        " UNION ALL SELECT 1 FROM dividend_benefits WHERE code = %s"
        " UNION ALL SELECT 1 FROM benefits WHERE code = %s LIMIT 1",
        (code, code, code, code, code),
    ).fetchone()
    if row is None:
        return False
    if "benefit_status" in fields:
        # 遷移制約は他の項目の保存より先に検証し、違反時は
        # 何も保存しない。現在と同じ値の「あり」でも、マスタ行が
        # 無ければ中央入口で作る（メンバー規則 #583）。
        new_status = fields.pop("benefit_status")
        current = current_benefit_status(conn, code)
        validate_benefit_status_transition(current, new_status)
        if new_status != current or new_status == "あり":
            fields["benefit_status"] = new_status
    if not fields:
        return True
    if fields.get("benefit_status") == "あり":
        # マスタ行の作成は中央入口に寄せる（#583）。benefits への
        # 他項目の保存は下の upsert がまとめて行う。
        _upsert_benefit_status(conn, code, "あり")
    cols = list(fields)
    conn.execute(
        f"INSERT INTO benefits(code, {', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * (len(cols) + 1))})"
        " ON CONFLICT(code) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols),
        (code, *fields.values()),
    )
    return True
