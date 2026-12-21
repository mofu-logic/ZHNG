"""EDINET財務系列からPBR・自己資本比率・時価総額・ROEを出す（#585）。

蓄積済みの財務系列キャッシュ（解析用DB）の直近年度と最新終値から、
一般的な定義で計算する。J-Quants依存は予想系（配当予想・業績
予想）だけとし、実績項目では補わない。根拠開示日は使った年度の
書類提出日を項目ごとに併せて返す。

- 自己資本: 日本基準は株主資本＋評価・換算差額等、IFRSは
  親会社帰属持分そのまま（その他の資本の構成要素は既に含まれる
  ため足さない）。
- 自己資本比率 = 自己資本 ÷ 総資産 × 100（%値）。自己資本が
  0以下でも負値・0として出す。
- PBR = 終値 ÷（自己資本 ÷（発行済株式総数 − 自己株式数））。
  自己資本0以下・株式数（控除後）0以下・終値無しは空欄。
- 時価総額（百万円）= 終値 ×（発行済株式総数 − 自己株式数）
  ÷ 1,000,000。自己株式を除く。株式数0以下・終値無しは空欄。
- ROE = 親会社株主に帰属する純利益 ÷ 期末自己資本 × 100
  （%値、期末ベース）。自己資本0以下は空欄。

入力が欠ける項目は空欄（None）とし、欠けた入力を0とみなさない
（自己株式数0は値として計算する）。計算できない項目の開示日は
Noneとする。直近年度が無い銘柄は全項目None。
"""
from datetime import datetime

from app.edinet_documents import normalize_stock_code
from app.timezones import JST

_EMPTY = {
    "pbr": None, "pbr_disc_date": None,
    "equity_ratio": None, "equity_ratio_disc_date": None,
    "market_cap_m": None, "market_cap_disc_date": None,
    "roe": None, "roe_disc_date": None,
}


def _value(values, absent, key):
    if key in absent or key not in values or values[key] is None:
        return None
    return float(values[key])


def _equity(values, absent, standard):
    shareholders = _value(values, absent, "shareholders_equity")
    if shareholders is None:
        return None
    if standard == "ifrs":
        return shareholders
    oci = _value(
        values, absent, "valuation_and_translation_adjustments")
    if oci is None:
        return None
    return shareholders + oci


def _shares_outstanding(values, absent):
    issued = _value(values, absent, "issued_shares")
    treasury = _value(values, absent, "treasury_shares")
    if issued is None or treasury is None:
        return None
    shares = issued - treasury
    return shares if shares > 0 else None


def _close(close_price):
    if close_price is None:
        return None
    close = float(close_price)
    return close if close > 0 else None


def _disc_date(submit_datetime):
    if submit_datetime is None:
        return None
    if isinstance(submit_datetime, datetime) \
            and submit_datetime.tzinfo is not None:
        return submit_datetime.astimezone(JST).date()
    return submit_datetime.date() \
        if isinstance(submit_datetime, datetime) else submit_datetime


def _latest_annual(conn, code):
    exists = conn.execute(
        "SELECT to_regclass('public.edinet_financial_series') AS reg"
    ).fetchone()
    if not exists or exists["reg"] is None:
        return None
    return conn.execute(
        "SELECT accounting_standard, values, absent_items,"
        " source_submit_datetime FROM edinet_financial_series"
        " WHERE stock_code = %s AND period_kind = 'annual'"
        " ORDER BY period_end DESC LIMIT 1",
        (normalize_stock_code(code),)).fetchone()


def latest_indicators(conn, code, close_price):
    """銘柄の最新指標と項目ごとの根拠開示日を返す。

    conn は解析用DB（edinet_financial_series を持つ）。蓄積が無い
    銘柄は全項目None。close_price は最新終値（無ければNone）。
    """
    row = _latest_annual(conn, code)
    if row is None:
        return dict(_EMPTY)
    values = row["values"] or {}
    absent = row["absent_items"] or []
    equity = _equity(values, absent, row["accounting_standard"])
    shares = _shares_outstanding(values, absent)
    close = _close(close_price)
    total_assets = _value(values, absent, "total_assets")
    profit = _value(
        values, absent, "profit_attributable_to_owners")

    pbr = None
    if close is not None and equity is not None and equity > 0 \
            and shares is not None:
        pbr = close / (equity / shares)
    equity_ratio = None
    if equity is not None and total_assets is not None \
            and total_assets > 0:
        equity_ratio = equity / total_assets * 100
    market_cap = None
    if close is not None and shares is not None:
        market_cap = close * shares / 1_000_000
    roe = None
    if profit is not None and equity is not None and equity > 0:
        roe = profit / equity * 100

    disc = _disc_date(row["source_submit_datetime"])
    result = {}
    for key, date_key, value in (
            ("pbr", "pbr_disc_date", pbr),
            ("equity_ratio", "equity_ratio_disc_date", equity_ratio),
            ("market_cap_m", "market_cap_disc_date", market_cap),
            ("roe", "roe_disc_date", roe)):
        result[key] = value
        result[date_key] = disc if value is not None else None
    return result
