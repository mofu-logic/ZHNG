"""投資信託一覧（/investment-trusts）のドメインロジック（Issue #90）。

対象は非上場の一般投資信託。ETF・REITは株の枠で扱うため含めない。
基準価額などの自動取得は行わず、手入力とCSV取り込みだけで更新する
（ADR 035）。評価額＝保有口数×基準価額（1万口あたり）÷10,000
（円未満は四捨五入）、損益＝評価額−取得額。表の分配金は毎月
分配される額で、カードの分配金1年分期待値はその合計×12。
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from app.config import ACCOUNT_TYPES, JST
from app.core.import_parsing import (
    ImportFormatError,
    ImportRowError,
    decode_import_text,
    resolve_import_rows,
)

# CSVで対応付けできる項目（フォームの並び順）。
IMPORT_FIELDS = (
    "fund_name", "account_type", "units", "base_price_yen",
    "base_date", "acquisition_amount_yen", "avg_price_yen",
    "monthly_distribution_yen",
)
_FIELD_LABELS = {
    "fund_name": "ファンド名",
    "account_type": "口座区分",
    "units": "保有口数",
    "base_price_yen": "基準価額",
    "base_date": "基準日",
    "acquisition_amount_yen": "取得額",
    "avg_price_yen": "平均取得単価",
    "monthly_distribution_yen": "分配金",
}
# 新規行で必須の項目（分配金は無ければ0、基準日は取り込み日、
# 口座区分は無ければ特定）。取得額は平均取得単価からの算出でも可。
_REQUIRED_NEW = ("units", "base_price_yen")

_SORT_SQL = {
    "fund_name": "fund_name",
    "broker": "broker",
    "account_type": "account_type",
    "units": "units",
    "base_price_yen": "base_price_yen",
    "base_date": "base_date",
    "evaluation_amount_yen": "units * base_price_yen",
    "acquisition_amount_yen": "acquisition_amount_yen",
    "profit_yen": "units * base_price_yen / 10000"
                  " - acquisition_amount_yen",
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
    return {
        "id": row["id"],
        "fund_name": row["fund_name"],
        "broker": row["broker"],
        "account_type": row["account_type"],
        "units": row["units"],
        "base_price_yen": (int(base_price)
                           if base_price == int(base_price)
                           else float(base_price)),
        "base_date": row["base_date"],
        "evaluation_amount_yen": evaluation,
        "acquisition_amount_yen": row["acquisition_amount_yen"],
        "profit_yen": evaluation - row["acquisition_amount_yen"],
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
            i["monthly_distribution_yen"] for i in items) * 12,
    }


def investment_trusts_value_yen(conn):
    """評価額合計（資産画面への取り込み用）。"""
    return list_investment_trusts(conn)["evaluation_total_yen"]


def _check_duplicate(conn, fund_name, broker, account_type,
                     exclude_id=None):
    row = conn.execute(
        "SELECT id FROM investment_trusts"
        " WHERE fund_name = %s AND broker = %s AND account_type = %s",
        (fund_name, broker, account_type),
    ).fetchone()
    if row is not None and row["id"] != exclude_id:
        raise InvestmentTrustDuplicateError(
            "同じファンドが同じ証券会社・口座区分に既に登録されて"
            "います。既存の行を編集してください")


def create_investment_trust(conn, *, fund_name, broker,
                            account_type, units,
                            base_price_yen, base_date,
                            acquisition_amount_yen,
                            monthly_distribution_yen):
    _check_duplicate(conn, fund_name, broker, account_type)
    row = conn.execute(
        "INSERT INTO investment_trusts(fund_name, broker,"
        " account_type, units,"
        " base_price_yen, base_date, acquisition_amount_yen,"
        " monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
        (fund_name, broker, account_type, units, base_price_yen,
         base_date,
         acquisition_amount_yen, monthly_distribution_yen),
    ).fetchone()
    conn.commit()
    return _out(row)


def update_investment_trust(conn, item_id, *, fund_name, broker,
                            account_type, units,
                            base_price_yen, base_date,
                            acquisition_amount_yen,
                            monthly_distribution_yen):
    _check_duplicate(conn, fund_name, broker, account_type,
                     exclude_id=item_id)
    row = conn.execute(
        "UPDATE investment_trusts SET fund_name = %s, broker = %s,"
        " account_type = %s, units = %s, base_price_yen = %s,"
        " base_date = %s, acquisition_amount_yen = %s,"
        " monthly_distribution_yen = %s"
        " WHERE id = %s RETURNING *",
        (fund_name, broker, account_type, units, base_price_yen,
         base_date,
         acquisition_amount_yen, monthly_distribution_yen, item_id),
    ).fetchone()
    if row is None:
        conn.rollback()
        raise InvestmentTrustNotFound(item_id)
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


def _parse_date(cell):
    text = (cell or "").strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ImportRowError("基準日が日付として解釈できません"
                         "（YYYY-MM-DD形式で指定してください）")


def _parse_import_row(cells):
    """CSV1行を型付きの値にする。理由文にCSVの実データは含めない。"""
    fund_name = (cells.get("fund_name") or "").strip()
    if not fund_name:
        raise ImportRowError("ファンド名が空です")
    if len(fund_name) > 200:
        raise ImportRowError("ファンド名が長すぎます（200文字まで）")
    account = (cells.get("account_type") or "").strip() or "特定"
    if account not in ACCOUNT_TYPES:
        # セルの値は理由に含めない（列の対応付け違いで金額等が
        # 混ざりうるため。保有インポートと同じ作法）。
        raise ImportRowError(
            "口座区分が不正です（"
            + "・".join(ACCOUNT_TYPES) + "のいずれか）")
    values = {"fund_name": fund_name, "account_type": account}
    for field in ("units", "acquisition_amount_yen",
                  "monthly_distribution_yen"):
        if field in cells:
            values[field] = _parse_number(
                cells[field], _FIELD_LABELS[field], integer=True)
    if "base_price_yen" in cells:
        values["base_price_yen"] = _parse_number(
            cells["base_price_yen"], _FIELD_LABELS["base_price_yen"],
            integer=False)
    if "avg_price_yen" in cells:
        values["avg_price_yen"] = _parse_number(
            cells["avg_price_yen"], _FIELD_LABELS["avg_price_yen"],
            integer=False)
    if "base_date" in cells and (cells["base_date"] or "").strip():
        values["base_date"] = _parse_date(cells["base_date"])
    return values


def import_investment_trusts_csv(conn, raw, mapping, broker,
                                 has_header=None, today=None):
    """CSVを取り込む。同じファンド×証券会社は上書き更新する。

    対応付けの無い項目は既存行では既存値を保ち、新規行では
    保有口数・基準価額と、取得額（平均取得単価からの算出
    でも可）が無いと失敗行になる。口座区分が無い・空の行は
    特定とする。基準日が
    無い場合は取り込み日を基準日とする（いつ入れたデータか
    分かるようにするため）。失敗行は理由とともに返し、他の行は
    取り込む（保有インポートと同じ作法）。
    """
    text = decode_import_text(raw)
    if text is None or "\x00" in text:
        raise ImportFormatError(
            "ファイルを UTF-8 / Shift_JIS として読み取れませんでした")
    rows, header_skipped = resolve_import_rows(
        text, mapping, has_header=has_header)
    today = today or datetime.now(JST).date()
    imported = 0
    failures = []
    for number, cells in rows:
        try:
            values = _parse_import_row(cells)
            _apply_import_row(conn, values, broker, today)
        except ImportRowError as e:
            conn.rollback()
            failures.append({"row": number, "reason": str(e)})
            continue
        # 失敗行のロールバックで成功行まで消えないよう行ごとに確定する
        conn.commit()
        imported += 1
    return {"imported": imported, "failed": len(failures),
            "failures": failures, "header_skipped": header_skipped}


def _acquisition_amount(values, units):
    """取得額。取得額の列があればその値、無ければ平均取得単価
    ×保有口数÷10,000（円未満は四捨五入）で算出する。"""
    if "acquisition_amount_yen" in values:
        return values["acquisition_amount_yen"]
    return evaluation_amount_yen(units, values["avg_price_yen"])


def _apply_import_row(conn, values, broker, today):
    existing = conn.execute(
        "SELECT * FROM investment_trusts"
        " WHERE fund_name = %s AND broker = %s AND account_type = %s",
        (values["fund_name"], broker, values["account_type"]),
    ).fetchone()
    if existing is None:
        missing = [f for f in _REQUIRED_NEW if f not in values]
        if ("acquisition_amount_yen" not in values
                and "avg_price_yen" not in values):
            missing.append("acquisition_amount_yen")
        if missing:
            raise ImportRowError(
                "新規のファンドには"
                + "・".join(_FIELD_LABELS[f] for f in missing)
                + "の対応付けが必要です（取得額は平均取得単価"
                "からの算出でも可）")
        acquisition = _acquisition_amount(values, values["units"])
        conn.execute(
            "INSERT INTO investment_trusts(fund_name, broker,"
            " account_type, units,"
            " base_price_yen, base_date, acquisition_amount_yen,"
            " monthly_distribution_yen)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (values["fund_name"], broker, values["account_type"],
             values["units"], values["base_price_yen"],
             values.get("base_date", today), acquisition,
             values.get("monthly_distribution_yen", 0)),
        )
        return
    merged = {field: values.get(field, existing[field])
              for field in ("units", "base_price_yen", "base_date",
                            "acquisition_amount_yen",
                            "monthly_distribution_yen")}
    if ("acquisition_amount_yen" not in values
            and "avg_price_yen" in values):
        merged["acquisition_amount_yen"] = _acquisition_amount(
            values, merged["units"])
    if "base_price_yen" in values and "base_date" not in values:
        # 基準価額だけ更新したら基準日も取り込み日に寄せる。
        merged["base_date"] = today
    conn.execute(
        "UPDATE investment_trusts SET units = %s,"
        " base_price_yen = %s, base_date = %s,"
        " acquisition_amount_yen = %s, monthly_distribution_yen = %s"
        " WHERE id = %s",
        (merged["units"], merged["base_price_yen"],
         merged["base_date"], merged["acquisition_amount_yen"],
         merged["monthly_distribution_yen"], existing["id"]),
    )
