"""J-Quants銘柄マスタ（上場銘柄一覧）の解析・スキーマ・参照（#502）。

/v2/equities/master は東証上場銘柄のみを対象とし、無料枠では
12週間遅延の基準日時点の一覧が返る。取得はanalysis-index側
（jquants_master_fetch.py）が行い、解析用DBへ蓄積する。webは
このモジュールの参照関数で解析用DBを読むだけとし、APIキーは
持たない（ADR 016）。

蓄積は最新基準日分だけを正とする。古い基準日の行は残しても
参照対象にしないため、上場廃止銘柄は新しい基準日で自然に
解決できなくなる（既存の登録銘柄の名称等は本体DB側に残る）。
"""
import json
from datetime import date

from app.edinet_documents import normalize_stock_code

MASTER_URL = "https://api.jquants.com/v2/equities/master"

# app.config は DATABASE_URL を要求するため analysis-index から
# import できない。業種表記揺れの寄せ先だけここに持つ
# （config.INDUSTRY_ALIASES と同じ内容に保つ）。
INDUSTRY_ALIASES = {
    "情報・通信": "情報・通信業",
    "証券業": "証券、商品先物取引業",
    "証券･商品先物取引業": "証券、商品先物取引業",
    "証券・商品先物取引業": "証券、商品先物取引業",
}

_COLUMNS = (
    "code", "stock_code", "as_of_date", "name", "name_en",
    "sector17", "sector17_name", "sector33", "sector33_name",
    "scale_category", "market_code", "market_name",
    "margin_code", "margin_name", "product_category", "payload",
)

_UPSERT_SQL = (
    f"INSERT INTO jquants_equities_master({', '.join(_COLUMNS)})"
    f" VALUES ({', '.join(['%s'] * len(_COLUMNS))})"
    " ON CONFLICT(code) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS[1:])
    + ", fetched_at = now()"
)

# 33業種名の表記揺れを東証の正式名へ寄せる（configの対応表に加え、
# J-Quantsの「情報･通信業」の中黒の揺れを吸収する）。
_SECTOR33_ALIASES = {"情報･通信業": "情報・通信業"}


def parse_master_payload(payload):
    """銘柄マスタ応答を蓄積用dictのリストへ変換する。

    形式が不正な場合・空の場合は理由付き ValueError（空の一覧で
    既存の蓄積を上書きしないため）。
    """
    if not isinstance(payload, dict) \
            or not isinstance(payload.get("data"), list) \
            or not payload["data"]:
        raise ValueError("J-Quants APIの応答に銘柄マスタ（data）が"
                         "ありません")
    rows = []
    for item in payload["data"]:
        if not isinstance(item, dict) or not item.get("Code") \
                or not item.get("CoName") or not item.get("Date"):
            raise ValueError("Code／CoName／Dateのない銘柄が"
                             "含まれています")
        try:
            as_of = date.fromisoformat(str(item["Date"]))
        except ValueError:
            raise ValueError("銘柄マスタの基準日が不正です")
        rows.append({
            "code": str(item["Code"]),
            "stock_code": normalize_stock_code(item["Code"]),
            "as_of_date": as_of,
            "name": str(item["CoName"]),
            "name_en": item.get("CoNameEn"),
            "sector17": item.get("S17"),
            "sector17_name": item.get("S17Nm"),
            "sector33": item.get("S33"),
            "sector33_name": item.get("S33Nm"),
            "scale_category": item.get("ScaleCat"),
            "market_code": item.get("Mkt"),
            "market_name": item.get("MktNm"),
            "margin_code": item.get("Mrgn"),
            "margin_name": item.get("MrgnNm"),
            "product_category": item.get("ProdCat"),
            "payload": item,
        })
    return rows


def ensure_master_schema(conn):
    """解析用DBの銘柄マスタ用テーブルを冪等に作成する。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jquants_equities_master ("
        " code text PRIMARY KEY,"
        " stock_code text,"
        " as_of_date date NOT NULL,"
        " name text NOT NULL,"
        " name_en text,"
        " sector17 text, sector17_name text,"
        " sector33 text, sector33_name text,"
        " scale_category text,"
        " market_code text, market_name text,"
        " margin_code text, margin_name text,"
        " product_category text,"
        " payload jsonb NOT NULL,"
        " fetched_at timestamptz NOT NULL DEFAULT now()"
        ")")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS jquants_equities_master_stock_idx"
        " ON jquants_equities_master(stock_code, as_of_date DESC)")


def store_master_rows(conn, rows):
    """銘柄マスタを銘柄単位で冪等に蓄積する。呼び出し側がコミット。"""
    for row in rows:
        values = [row[c] for c in _COLUMNS]
        values[-1] = json.dumps(row["payload"], ensure_ascii=False)
        conn.execute(_UPSERT_SQL, values)


def latest_as_of(conn):
    """蓄積済み銘柄マスタの最新基準日。無ければ None。"""
    row = conn.execute(
        "SELECT MAX(as_of_date) AS as_of_date"
        " FROM jquants_equities_master").fetchone()
    return row["as_of_date"] if row else None


def last_fetched_at(conn):
    """銘柄マスタの最終取得日時。無ければ None。"""
    row = conn.execute(
        "SELECT MAX(fetched_at) AS fetched_at"
        " FROM jquants_equities_master").fetchone()
    return row["fetched_at"] if row else None


def lookup_master(conn, code):
    """最新基準日の銘柄マスタ行を返す。無ければ None。"""
    stock_code = normalize_stock_code(code)
    return conn.execute(
        f"SELECT {', '.join(_COLUMNS[:-1])}, fetched_at"
        " FROM jquants_equities_master"
        " WHERE stock_code = %s"
        " AND as_of_date = (SELECT MAX(as_of_date)"
        "                    FROM jquants_equities_master)"
        " ORDER BY code LIMIT 1",
        (stock_code,)).fetchone()


def list_latest_master(conn):
    """最新基準日の全銘柄を stock_code -> 行 の dict で返す。"""
    rows = conn.execute(
        f"SELECT {', '.join(_COLUMNS[:-1])}"
        " FROM jquants_equities_master"
        " WHERE as_of_date = (SELECT MAX(as_of_date)"
        "                     FROM jquants_equities_master)"
    ).fetchall()
    return {r["stock_code"]: r for r in rows if r["stock_code"]}


def market_label(row):
    """stocks.market に保持する市場表示（東証＋市場区分）。

    市場区分が「その他」（ETF・REIT等）の場合は区分を付けず
    「東証」とする。
    """
    segment = (row.get("market_name") or "").strip()
    if not segment or segment == "その他":
        return "東証"
    return f"東証（{segment}）"


def industry_label(row):
    """stocks.industry に保持する業種名（33業種、正式名へ寄せる）。"""
    name = (row.get("sector33_name") or "").strip()
    if not name:
        return None
    name = _SECTOR33_ALIASES.get(name, name)
    return INDUSTRY_ALIASES.get(name, name)
