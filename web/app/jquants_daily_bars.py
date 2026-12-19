"""J-Quants日足株価の解析・スキーマ（Issue #542）。

/v2/equities/bars/daily を日付単位で全銘柄分蓄積し、過去株価が
要る分析（利回りサイクル判定など）の材料にする。取得（HTTP）と
常駐ループは jquants_daily_bars_fetch.py。APIキーは
analysis-indexだけが持ち、webは解析用DBを読むだけ（ADR 016・026）。

無料枠は過去2年・12週間遅延。現在の株価の正は株式相場表
（ADR 020）のままで、こちらは過去分の補完として蓄積する。

保存列は日付・コード・四本値（調整前）・出来高・売買代金・
調整係数。2年の窓を過ぎた日は再取得できないため、四本値まで
持つ。調整後終値は保存せず、調整前終値×調整係数で計算する
（調整係数は後から変わらない値）。payload（jsonb）は持たない。
"""
from datetime import date
from decimal import Decimal, InvalidOperation

from app.edinet_documents import normalize_stock_code
from app.jquants_fins import available_to, backfill_from
from app.jquants_rate_limit import DEFAULT_INTERVAL_SECONDS

__all__ = [
    "DAILY_BARS_URL", "DEFAULT_INTERVAL_SECONDS", "available_to",
    "backfill_from", "ensure_daily_bars_schema",
    "parse_daily_bars_payload", "store_daily_bars_rows",
]

DAILY_BARS_URL = "https://api.jquants.com/v2/equities/bars/daily"

# (列名, API項目名) 四本値は調整前、調整係数で調整後を計算する。
_NUMBER_FIELDS = (
    ("open", "O"), ("high", "H"), ("low", "L"), ("close", "C"),
    ("volume", "Vo"), ("turnover_value", "Va"),
    ("adj_factor", "AdjFactor"),
)

_COLUMNS = ("bar_date", "code", "stock_code") + tuple(
    name for name, _ in _NUMBER_FIELDS)

_UPSERT_SQL = (
    f"INSERT INTO jquants_daily_bars({', '.join(_COLUMNS)})"
    f" VALUES ({', '.join(['%s'] * len(_COLUMNS))})"
    " ON CONFLICT(bar_date, code) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS[2:])
    + ", fetched_at = now()"
)


def _parse_number(value, field):
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{field} が数値ではありません")
    if not number.is_finite():
        raise ValueError(f"{field} が数値ではありません")
    return number


def parse_daily_bars_payload(payload):
    """日足応答を蓄積用dictのリストへ変換する。

    形式が不正な場合は理由付き ValueError。休場日は空リストで
    返る前提のため、空はエラーにしない（進捗を進めるため）。
    約定のない日は終値等が null でも行として残す。調整後終値
    （AdjC等）は正にしないため読まない。
    """
    if not isinstance(payload, dict) \
            or not isinstance(payload.get("data"), list):
        raise ValueError("J-Quants APIの応答に日足株価（data）が"
                         "ありません")
    rows = []
    for item in payload["data"]:
        if not isinstance(item, dict) or not item.get("Date") \
                or not item.get("Code"):
            raise ValueError("Date／Codeのない日足が含まれています")
        try:
            bar_date = date.fromisoformat(str(item["Date"]))
        except ValueError:
            raise ValueError("日足の日付が不正です")
        row = {
            "bar_date": bar_date,
            "code": str(item["Code"]),
            "stock_code": normalize_stock_code(item["Code"]),
        }
        for column, field in _NUMBER_FIELDS:
            row[column] = _parse_number(item.get(field), field)
        rows.append(row)
    return rows


def ensure_daily_bars_schema(conn):
    """解析用DBの日足用テーブルを冪等に作成する。"""
    number_columns = ", ".join(
        f"{name} numeric" for name, _ in _NUMBER_FIELDS)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jquants_daily_bars ("
        " bar_date date NOT NULL,"
        " code text NOT NULL,"
        " stock_code text,"
        f" {number_columns},"
        " fetched_at timestamptz NOT NULL DEFAULT now(),"
        " PRIMARY KEY (bar_date, code)"
        ")")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS jquants_daily_bars_stock_idx"
        " ON jquants_daily_bars(stock_code, bar_date DESC)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jquants_daily_bars_progress ("
        " id integer PRIMARY KEY,"
        " latest_fetched_date date,"
        " backfill_next_date date,"
        " backfill_from_date date,"
        " updated_at timestamptz"
        ")")


def store_daily_bars_rows(conn, rows):
    """日付・銘柄単位で冪等に蓄積する。呼び出し側がコミット。"""
    if not rows:
        return
    with conn.cursor() as cursor:
        cursor.executemany(
            _UPSERT_SQL,
            [[row[c] for c in _COLUMNS] for row in rows])
