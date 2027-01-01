"""銘柄一覧 CSV エクスポートの列選択と整形（Issue #1015）。

全モード共通で、カラムは表示列の品ぞろえ（操作列を除く）と
する。columns クエリ（カンマ区切りの列キー）で限定でき、
操作列（ops）を指定しても出さない。未指定時はモードの初期
表示列。整形は画面表示と同じ関数を使う。該当しない項目は
画面どおり「―」とする。
"""
import csv
import io

from app.formatting import (
    fmt_pct,
    fmt_pct_signed,
    fmt_pct_value,
    fmt_price,
    fmt_signed,
    fmt_yen,
)


def _months(months):
    months = list(months or [])
    if not months:
        return "―"
    return "・".join(f"{m}月" for m in months)


def _date(value):
    return value.isoformat() if value else "―"


def _holding_value(item, key):
    """保有／優待／すべてモードの1セル（行は core.stock_list の item）。"""
    if key == "code":
        return item["code"]
    if key == "name":
        return item["name"] or ""
    if key == "account":
        return item["account_type"] if item["is_holding"] else "―"
    if key == "broker":
        return (item["broker"] or "") if item["is_holding"] else "―"
    if key == "cur_price":
        return fmt_price(item["cur_price"])
    if key == "target_price":
        if not item["is_candidate"]:
            return "―"
        return fmt_price(item["target_price"])
    if key == "priority":
        if not item["is_candidate"]:
            return "―"
        return item["priority"] or "―"
    if key == "avg_price":
        return fmt_price(item["avg_price"])
    if key == "shares":
        return str(item["shares"]) if item["shares"] is not None else "―"
    if key == "value":
        return fmt_yen(item["value"])
    if key == "pnl":
        return fmt_signed(item["pnl"])
    if key == "pnl_ratio":
        return fmt_pct(item["pnl_ratio"])
    if key in ("y_buy", "y_now", "yb_now"):
        return fmt_pct(item[key])
    if key == "div_amt":
        return fmt_yen(item["div_amt"])
    if key == "benefit_status":
        return item["benefit_status"] or "未設定"
    if key == "benefit_months":
        return _months(item["benefit_record_months"])
    if key == "benefit_desc":
        return item["benefit_desc"] or ""
    if key == "benefit_value":
        return fmt_yen(item["benefit_value"])
    if key == "policy":
        return item["policy"] or ""
    if key == "judgment_on":
        return _date(item["judgment_on"]) if item["judgment_on"] else ""
    if key == "judgment_note":
        return item["judgment_note"] or ""
    if key == "funding":
        return "候補" if item["funding_target"] else "―"
    if key == "benefit_updated_on":
        return _date(item["benefit_updated_on"])
    return ""


def _candidate_value(row, key):
    """購入候補モードの1セル（行は _candidate_out の dict）。"""
    if key == "code":
        return row["code"]
    if key == "name":
        return row["name"] or ""
    if key == "benefit_status":
        return row["benefit_status"]
    if key == "close_price":
        return fmt_price(row["close_price"])
    if key == "change":
        if row["change"] is None:
            return "―"
        return (f"{fmt_signed(row['change'])}"
                f"（{fmt_pct_signed(row['change_pct'])}）")
    if key in ("dividend_yield", "equity_ratio", "roe",
               "benefit_yield"):
        return fmt_pct_value(row[key])
    if key in ("per", "pbr", "target_price"):
        return fmt_price(row[key])
    if key == "benefit_months":
        return _months(row["benefit_record_months"])
    if key == "benefit_desc":
        return row["benefit_desc"] or ""
    if key == "benefit_value":
        return fmt_yen(row["benefit_value"])
    if key == "policy":
        return row["policy"] or ""
    if key == "priority":
        return row["priority"] or ""
    if key == "memo":
        return row["memo"] or ""
    if key == "judgment":
        return row["judgment_updated_on"] or "―"
    if key == "benefit_updated_on":
        return row["benefit_updated_on"] or "―"
    return ""


_VALUE_FUNCS = {"holding": _holding_value, "candidate": _candidate_value}


def select_columns(columns, column_mode, columns_param):
    """CSV に出す列定義を選ぶ。

    columns_param（columns クエリ）があればそのキー順に限定し、
    操作列と未知のキーは落とす。有効なキーが1つも無ければ
    初期表示列に落とす。未指定時は初期表示列（操作列を除く）。
    """
    by_key = {c["key"]: c for c in columns}
    if columns_param:
        selected = []
        for key in columns_param.split(","):
            key = key.strip()
            if key in by_key and key != "ops" and by_key[key] not in selected:
                selected.append(by_key[key])
        if selected:
            return selected
    return [c for c in columns
            if column_mode in c["modes"] and c["key"] != "ops"]


def csv_text(rows, columns, column_mode, columns_param, kind):
    """行の一覧を CSV 文字列にする（ヘッダー付き、CRLF）。"""
    selected = select_columns(columns, column_mode, columns_param)
    value = _VALUE_FUNCS[kind]
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([c["label"] for c in selected])
    for row in rows:
        writer.writerow([value(row, c["key"]) for c in selected])
    return buf.getvalue()
