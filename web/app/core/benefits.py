"""優待状態のサービス層と、分割先への入口。

関心事ごとの実体は分割先モジュールに置く（Issue #441）。
- 優待状態（遷移制約・反映・優待レコードの更新）: このモジュール
- 優待メモ（表示・一覧・期限アラート・保存）: benefit_memos.py
- 業種別集計（正規化・内訳・色）: industry.py

従来の app.core.benefits 経由の import（services.py の再エクスポート、
テストの直接 import）はそのまま使えるよう、分割先の名前をここで
再エクスポートする。関数は接続済みの conn を受け取り、呼び出し側が
コミットする。
"""

from datetime import datetime
from decimal import Decimal

from app.config import JST
from app.core.benefit_memos import (
    BENEFIT_MEMO_FIELDS as BENEFIT_MEMO_FIELDS,
    benefit_deadline_alerts as benefit_deadline_alerts,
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
    "benefit_deadline_alerts",
    "current_benefit_status", "get_benefit_memo_row",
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


def _today():
    return datetime.now(JST).date()


def _upsert_benefit_status(conn, code, new_status):
    """benefits へステータスを書き込む（行が無ければ作る）。

    「あり」になったとき登録日が空ならその日を入れる。新規行でも
    「あり」のときだけ登録日を入れ、それ以外は空のままにする
    （created_on に既定値は無い。登録日はデータだけ残し、画面・
    View には出さない。Issue #956）。
    優待更新日（benefit_updated_on）は、状態が実際に変わった
    ときだけ当日（JST）へ進める。行が無い銘柄の現在状態は
    「未設定」として比べ、同じ値での保存では進めない。
    """
    current = current_benefit_status(conn, code)
    updated_on = _today() if new_status != current else None
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, created_on,"
        " benefit_updated_on)"
        " VALUES (%s, %s,"
        " CASE WHEN %s = 'あり' THEN CURRENT_DATE END, %s)"
        " ON CONFLICT(code) DO UPDATE SET"
        " benefit_status = EXCLUDED.benefit_status,"
        " created_on = CASE"
        " WHEN EXCLUDED.benefit_status = 'あり'"
        " THEN COALESCE(benefits.created_on, CURRENT_DATE)"
        " ELSE benefits.created_on END,"
        " benefit_updated_on = COALESCE("
        " EXCLUDED.benefit_updated_on, benefits.benefit_updated_on)",
        (code, new_status, new_status, updated_on),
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


def update_benefit(conn, code, **fields):
    """Partial update of the benefit fields (benefit_value /
    benefit_desc / benefit_record_months / benefit_official_url),
    whose source of truth is now the benefits table (#114, #579).
    Fields omitted by the caller keep their stored value; a field
    explicitly set to None is cleared (record months clear to []).
    Judgment fields are not handled here anymore (they live in
    stock_judgments). An empty update only checks that the stock
    exists. A candidate-only stock etc. is accepted too, so the
    detail page can edit benefit facts in place (Issue #608).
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
    # 銘柄詳細に出る銘柄（stocks／候補／保有／benefits の
    # いずれかに居る）を受け付ける。どれにも居ないコードは未知。
    row = conn.execute(
        "SELECT 1 FROM stocks WHERE code = %s"
        " UNION ALL SELECT 1 FROM candidates WHERE code = %s"
        " UNION ALL SELECT 1 FROM holdings WHERE code = %s"
        " UNION ALL SELECT 1 FROM benefits WHERE code = %s LIMIT 1",
        (code, code, code, code),
    ).fetchone()
    if row is None:
        return False
    if "benefit_status" in fields:
        # 遷移制約は他の項目の保存より先に検証し、違反時は
        # 何も保存しない。現在と同じ値の「あり」でも中央入口を
        # 通し、登録日が空なら埋める。
        new_status = fields.pop("benefit_status")
        current = current_benefit_status(conn, code)
        validate_benefit_status_transition(current, new_status)
        if new_status != current or new_status == "あり":
            fields["benefit_status"] = new_status
    if not fields:
        return True
    # 優待更新日は優待の事実が実際に変わったときだけ進める
    # （Issue #956）。保存前の値と比べ、同じ値での保存では
    # 進めない。状態が「あり」への変更では中央入口
    # （_upsert_benefit_status）も同じ日を書く。
    current_row = conn.execute(
        "SELECT benefit_value, benefit_desc, benefit_record_months,"
        " benefit_official_url FROM benefits WHERE code = %s",
        (code,),
    ).fetchone()
    status_changed = (
        "benefit_status" in fields
        and fields["benefit_status"] != current_benefit_status(conn, code))
    if status_changed or _benefit_facts_changed(current_row, fields):
        fields["benefit_updated_on"] = _today()
    if fields.get("benefit_status") == "あり":
        # 登録日の補填は中央入口に寄せる。benefits への他項目の
        # 保存は下の upsert がまとめて行う。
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


def _benefit_facts_changed(current_row, fields):
    """状態以外の優待の事実が保存前と実際に異なるか（#956）。

    行が無い銘柄は全項目が未入力として比べる。体感額は数値の
    型違いだけの同値（5000.0 と 5000）を「変わらない」とし、
    権利確定月は空と未入力を同じものとして比べる。
    """
    current = dict(current_row) if current_row else {}
    for key in ("benefit_value", "benefit_desc",
                "benefit_record_months", "benefit_official_url"):
        if key not in fields:
            continue
        new = fields[key]
        old = current.get(key)
        if key == "benefit_value":
            if (old is None) != (new is None):
                return True
            if old is not None and Decimal(str(old)) != Decimal(str(new)):
                return True
        elif key == "benefit_record_months":
            if list(old or []) != list(new or []):
                return True
        elif (old or None) != (new or None):
            return True
    return False
