"""投資信託一覧（/investment-trusts）のドメインロジック（Issue #90）。

対象は非上場の一般投資信託。ETF・REITは株の枠で扱うため含めない。
基準価額などの自動取得は行わず、手入力とCSV取り込みだけで更新する
（ADR 035）。評価額＝保有口数×基準価額（1万口あたり）÷10,000
（円未満は四捨五入）、損益＝評価額−（保有口数×平均取得額
（1万口あたり）÷10,000、四捨五入）。表の分配金は毎月
分配される額で、カードの年間分配金予想はその合計×12
（空は0として扱う）。
データ更新日は入力せず、投入日（保存した日、JST）を自動設定する。
CSV取り込みでは分配金の取扱い・分配金を上書きしない（Issue #655）。
口座区分・分配金の取扱い・分配金は未設定（NULL）を許し、投入時に
初期値で埋めない（Issue #657）。
保有の追加・編集・削除・CSV取り込みでは、その日の評価額合計と
取得額合計を日次記録へ残す（資産の推移グラフ、Issue #980）。
口座区分は証券会社の記載そのままの文字列で保持する（最大100字、
正規化は前後の空白除去のみ。Issue #659）。株式側の許可リスト
（ACCOUNT_TYPES）では弾かず、未設定にも寄せない。CSVの
再インポートの突き合わせもその文字列で行う。
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from app.config import DISTRIBUTION_COURSES, JST
from app.core.import_parsing import (
    ImportFormatError,
    ImportRowError,
    decode_import_text,
    resolve_import_rows,
)

# CSVで対応付けできる項目（フォームの並び順）。分配金の取扱い・
# 分配金・データ更新日は対応付けから外す（Issue #655）。
IMPORT_FIELDS = (
    "fund_name", "account_type",
    "units", "base_price_yen",
    "avg_acquisition_amount_yen",
)
_FIELD_LABELS = {
    "fund_name": "ファンド名",
    "account_type": "口座区分",
    "units": "保有口数",
    "base_price_yen": "基準価額",
    "avg_acquisition_amount_yen": "平均取得額",
}
# 新規行で必須の項目（口座区分・分配金の取扱い・分配金は空で
# 登録し、データ更新日は投入日）。平均取得額は
# CSVの平均取得単価を直接入れる（Issue #653 補足2）。
_REQUIRED_NEW = ("units", "base_price_yen",
                 "avg_acquisition_amount_yen")

_SORT_SQL = {
    "fund_name": "fund_name",
    "broker": "broker",
    "account_type": "account_type",
    "distribution_course": "distribution_course",
    "units": "units",
    "base_price_yen": "base_price_yen",
    "base_date": "base_date",
    "evaluation_amount_yen": "units * base_price_yen",
    "avg_acquisition_amount_yen": "avg_acquisition_amount_yen",
    "profit_yen": "units * (base_price_yen"
                  " - avg_acquisition_amount_yen) / 10000",
    "monthly_distribution_yen": "monthly_distribution_yen",
}


class InvestmentTrustNotFound(Exception):
    """指定した投資信託が無い。"""


class InvestmentTrustDuplicateError(Exception):
    """同じファンド×証券会社が既に登録されている。"""


def evaluation_amount_yen(units, base_price_yen):
    """評価額（円）。口数×基準価額÷10,000を四捨五入する。"""
    value = (Decimal(units) * Decimal(str(base_price_yen))
             / Decimal(10000))
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _out(row):
    evaluation = evaluation_amount_yen(row["units"],
                                       row["base_price_yen"])
    base_price = row["base_price_yen"]
    avg_acquisition = row["avg_acquisition_amount_yen"]
    return {
        "id": row["id"],
        "fund_name": row["fund_name"],
        "broker": row["broker"],
        "account_type": row["account_type"],
        "distribution_course": row["distribution_course"],
        "units": row["units"],
        "base_price_yen": (int(base_price)
                           if base_price == int(base_price)
                           else float(base_price)),
        "base_date": row["base_date"],
        "evaluation_amount_yen": evaluation,
        "avg_acquisition_amount_yen": (
            int(avg_acquisition)
            if avg_acquisition == int(avg_acquisition)
            else float(avg_acquisition)),
        "profit_yen": evaluation - evaluation_amount_yen(
            row["units"], avg_acquisition),
        "monthly_distribution_yen": row["monthly_distribution_yen"],
    }


def list_investment_trusts(conn, sort_key=None, sort_dir=None):
    """一覧とカードの合計を返す。並べ替えはサーバ側（ADR-008）。"""
    expr = _SORT_SQL.get(sort_key or "")
    if expr:
        direction = "DESC" if sort_dir == "desc" else "ASC"
        order = f"{expr} {direction}, fund_name, broker, id"
    else:
        order = "fund_name, broker, id"
    rows = conn.execute(
        f"SELECT * FROM investment_trusts ORDER BY {order}"
    ).fetchall()
    items = [_out(r) for r in rows]
    return {
        "items": items,
        "evaluation_total_yen": sum(
            i["evaluation_amount_yen"] for i in items),
        "profit_total_yen": sum(i["profit_yen"] for i in items),
        "annual_distribution_yen": sum(
            i["monthly_distribution_yen"] or 0 for i in items) * 12,
    }


def investment_trusts_value_yen(conn):
    """評価額合計（資産と収入画面への取り込み用）。"""
    return list_investment_trusts(conn)["evaluation_total_yen"]


def record_investment_trust_daily_total(conn, on_date,
                                        overwrite=True):
    """その日の投資信託の評価額合計と取得額合計を記録する。

    資産の推移グラフ（Issue #980）用。投資信託は基準価額を
    自動取得しないため、過去の評価額は後から作れない。保有の
    追加・編集・削除・CSV取り込みの当日と、夜間バッチで前日分を
    記録し、同じ日の再記録は最新の合計で上書きする（冪等）。
    評価額は一覧の合計（ファンドごとの四捨五入の和）、取得額は
    保有口数×平均取得額÷10,000（ファンドごとに四捨五入）の和。
    コミットは呼び出し側が行う。
    """
    items = list_investment_trusts(conn)["items"]
    evaluation = sum(i["evaluation_amount_yen"] for i in items)
    acquisition = sum(
        evaluation_amount_yen(i["units"],
                              i["avg_acquisition_amount_yen"])
        for i in items)
    conflict = (
        " ON CONFLICT (record_date) DO UPDATE SET"
        " evaluation_amount_yen = EXCLUDED.evaluation_amount_yen,"
        " acquisition_amount_yen = EXCLUDED.acquisition_amount_yen"
        if overwrite else
        " ON CONFLICT (record_date) DO NOTHING")
    conn.execute(
        "INSERT INTO investment_trust_daily_records(record_date,"
        " evaluation_amount_yen, acquisition_amount_yen)"
        " VALUES (%s, %s, %s)" + conflict,
        (on_date, evaluation, acquisition),
    )
    return {"record_date": on_date,
            "evaluation_amount_yen": evaluation,
            "acquisition_amount_yen": acquisition}


def record_investment_trust_daily_total_if_started(conn, on_date):
    """夜間バッチ用。保有も記録も無い間は記録を始めない。

    記録開始日より前はグラフに出さないため、投資信託が無い
    期間に 0 の記録を先回りして作ると、後から保有を始めた
    ときに「記録開始前」が実際より前に見えてしまう。保有が
    あるか、既に記録が始まっている場合だけ記録する（全て
    削除した後の 0 も続けて記録する）。コミットは呼び出し側。
    """
    started = conn.execute(
        "SELECT 1 FROM investment_trusts"
        " UNION ALL SELECT 1 FROM investment_trust_daily_records"
        " LIMIT 1").fetchone()
    if started is None:
        return None
    # その日の記録が既にある場合は上書きしない。保有の更新で
    # 残した当日の記録が、その日の最新の合計だからである
    # （深夜の更新を前日の記録へ繰り上げない）。
    return record_investment_trust_daily_total(
        conn, on_date, overwrite=False)


def _check_duplicate(conn, fund_name, broker, account_type,
                     distribution_course, exclude_id=None):
    # 口座区分・分配金の取扱いのどちらかが未設定なら、未設定同士・
    # 設定済みとの並存を許す。両方設定済みの同じ組み合わせだけ
    # 重複として弾く（Issue #657）。
    if account_type is None or distribution_course is None:
        return
    row = conn.execute(
        "SELECT id FROM investment_trusts"
        " WHERE fund_name = %s AND broker = %s"
        " AND account_type = %s AND distribution_course = %s",
        (fund_name, broker, account_type, distribution_course),
    ).fetchone()
    if row is not None and row["id"] != exclude_id:
        raise InvestmentTrustDuplicateError(
            "同じファンドが同じ証券会社・口座区分・分配金の"
            "取扱いに既に登録されています。既存の行を編集して"
            "ください")


def _today():
    """投入日（当日、JST）。データ更新日はこれを自動設定する。"""
    return datetime.now(JST).date()


def create_investment_trust(conn, *, fund_name, broker,
                            account_type, distribution_course,
                            units,
                            base_price_yen,
                            avg_acquisition_amount_yen,
                            monthly_distribution_yen):
    _check_duplicate(conn, fund_name, broker, account_type,
                     distribution_course)
    row = conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING *",
        (fund_name, broker, account_type, distribution_course,
         units, base_price_yen,
         _today(),
         avg_acquisition_amount_yen, monthly_distribution_yen),
    ).fetchone()
    record_investment_trust_daily_total(conn, _today())
    conn.commit()
    return _out(row)


def update_investment_trust(conn, item_id, *, fund_name, broker,
                            account_type, distribution_course,
                            units,
                            base_price_yen,
                            avg_acquisition_amount_yen,
                            monthly_distribution_yen):
    _check_duplicate(conn, fund_name, broker, account_type,
                     distribution_course, exclude_id=item_id)
    row = conn.execute(
        "UPDATE investment_trusts SET fund_name = %s, broker = %s,"
        " account_type = %s, distribution_course = %s,"
        " units = %s, base_price_yen = %s,"
        " base_date = %s, avg_acquisition_amount_yen = %s,"
        " monthly_distribution_yen = %s"
        " WHERE id = %s RETURNING *",
        (fund_name, broker, account_type, distribution_course,
         units, base_price_yen, _today(),
         avg_acquisition_amount_yen, monthly_distribution_yen, item_id),
    ).fetchone()
    if row is None:
        conn.rollback()
        raise InvestmentTrustNotFound(item_id)
    record_investment_trust_daily_total(conn, _today())
    conn.commit()
    return _out(row)


def delete_investment_trust(conn, item_id):
    row = conn.execute(
        "DELETE FROM investment_trusts WHERE id = %s RETURNING *",
        (item_id,),
    ).fetchone()
    if row is None:
        conn.rollback()
        raise InvestmentTrustNotFound(item_id)
    record_investment_trust_daily_total(conn, _today())
    conn.commit()
    return _out(row)


def _parse_number(cell, label, *, integer):
    text = (cell or "").replace(",", "").strip()
    try:
        number = int(text) if integer else Decimal(text)
    except (ValueError, InvalidOperation):
        raise ImportRowError(f"{label}が数値として解釈できません")
    if not integer and not number.is_finite():
        raise ImportRowError(f"{label}が数値として解釈できません")
    if number < 0:
        raise ImportRowError(f"{label}が負の値です")
    return number


def _parse_import_row(cells):
    """CSV1行を型付きの値にする。理由文にCSVの実データは含めない。"""
    fund_name = (cells.get("fund_name") or "").strip()
    if not fund_name:
        raise ImportRowError("ファンド名が空です")
    if len(fund_name) > 200:
        raise ImportRowError("ファンド名が長すぎます（200文字まで）")
    # 口座区分はCSVの文字列をそのまま入れる（Issue #659）。
    # 正規化は前後の空白（全角空白含む）の除去だけで、全角／
    # 半角・内部空白の違いは別表記として扱う。空・列が無い
    # 場合は未設定で取り込み、初期値では埋めない。最大100字
    # （空白除去後）を超える行は失敗行にする。
    account = (cells.get("account_type") or "").strip()
    if len(account) > 100:
        raise ImportRowError("口座区分が長すぎます（100文字まで）")
    account = account or None
    values = {"fund_name": fund_name, "account_type": account}
    if "units" in cells:
        values["units"] = _parse_number(
            cells["units"], _FIELD_LABELS["units"], integer=True)
    if "base_price_yen" in cells:
        values["base_price_yen"] = _parse_number(
            cells["base_price_yen"], _FIELD_LABELS["base_price_yen"],
            integer=False)
    if "avg_acquisition_amount_yen" in cells:
        values["avg_acquisition_amount_yen"] = _parse_number(
            cells["avg_acquisition_amount_yen"],
            _FIELD_LABELS["avg_acquisition_amount_yen"],
            integer=False)
    return values


def import_investment_trusts_csv(conn, raw, mapping, broker,
                                 has_header=None, today=None):
    """CSVを取り込む。突き合わせはファンド名×証券会社×口座区分。

    分配金の取扱い・分配金はCSVで上書きしない。同じキー行が
    複数ある場合は、1回の取り込みで同じ既存行を二重更新せず、
    未更新の既存行へ順に対応付ける。対応する既存行が無ければ
    分配金の取扱い・分配金を空のまま新規登録する（受取・再投資
    がそろった後の行も空の新規行になる。Issue #657）。
    対応付けの無い項目は既存行では既存値を保ち、新規行では
    保有口数・基準価額・平均取得額（CSVの平均取得単価を直接
    入れる）が無いと失敗行になる。口座区分はCSVの文字列を
    そのまま入れ、突き合わせもその文字列で行う（無い・空の
    行は未設定、100字を超える行は失敗行。Issue #659）。
    データ更新日は投入日を自動設定する。失敗行は
    理由とともに返し、他の行は取り込む（保有インポートと
    同じ作法）。失敗した行は既存行を消費しない。
    """
    text = decode_import_text(raw)
    if text is None or "\x00" in text:
        raise ImportFormatError(
            "ファイルを UTF-8 / Shift_JIS として読み取れませんでした")
    rows, header_skipped = resolve_import_rows(
        text, mapping, has_header=has_header)
    today = today or _today()
    imported = 0
    failures = []
    used_ids = set()
    for number, cells in rows:
        try:
            values = _parse_import_row(cells)
            _apply_import_row(conn, values, broker, today, used_ids)
        except ImportRowError as e:
            conn.rollback()
            failures.append({"row": number, "reason": str(e)})
            continue
        # 失敗行のロールバックで成功行まで消えないよう行ごとに確定する
        conn.commit()
        imported += 1
    if imported:
        record_investment_trust_daily_total(conn, today)
        conn.commit()
    return {"imported": imported, "failed": len(failures),
            "failures": failures, "header_skipped": header_skipped}


def _apply_import_row(conn, values, broker, today, used_ids):
    rows = conn.execute(
        "SELECT * FROM investment_trusts"
        " WHERE fund_name = %s AND broker = %s"
        " AND account_type IS NOT DISTINCT FROM %s",
        (values["fund_name"], broker, values["account_type"]),
    ).fetchall()
    # 未更新の既存行へ、分配金の取扱いの順（受取→再投資→
    # 未設定）で対応付ける。新規登録した行も used_ids に入る
    # ため、同じ取り込みの中で二重更新しない。
    def course_rank(row):
        course = row["distribution_course"]
        if course in DISTRIBUTION_COURSES:
            return DISTRIBUTION_COURSES.index(course)
        return len(DISTRIBUTION_COURSES)
    unused = sorted(
        (r for r in rows if r["id"] not in used_ids),
        key=lambda r: (course_rank(r), r["id"]))
    if unused:
        existing = unused[0]
        merged = {field: values.get(field, existing[field])
                  for field in ("units", "base_price_yen",
                                "avg_acquisition_amount_yen")}
        conn.execute(
            "UPDATE investment_trusts SET units = %s,"
            " base_price_yen = %s, base_date = %s,"
            " avg_acquisition_amount_yen = %s"
            " WHERE id = %s",
            (merged["units"], merged["base_price_yen"], today,
             merged["avg_acquisition_amount_yen"], existing["id"]),
        )
        used_ids.add(existing["id"])
        return
    missing = [f for f in _REQUIRED_NEW if f not in values]
    if missing:
        raise ImportRowError(
            "新規のファンドには"
            + "・".join(_FIELD_LABELS[f] for f in missing)
            + "の対応付けが必要です")
    row = conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, distribution_course, units,"
        " base_price_yen, base_date, avg_acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (values["fund_name"], broker, values["account_type"],
         None, values["units"],
         values["base_price_yen"], today,
         values["avg_acquisition_amount_yen"], None),
    ).fetchone()
    used_ids.add(row["id"])
