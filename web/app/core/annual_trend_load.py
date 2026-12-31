"""銘柄詳細「年次推移」のデータ読み込み（Issue #948）。

年次系列・会社予想・過去の期末株価は解析用DBの蓄積から読む
（webは読むだけ、ADR 016）。解析用DBが未設定・接続できない・
蓄積テーブルが無い場合は、年次推移を空にして画面自体は出す
（直近の指標は本体DBの読み口から出すため影響しない）。

期末株価は本体DBの日次スナップショット終値を正とし、無い年は
蓄積した日足終値で補う。期末日から31日以内で最も新しい終値を
その年の期末株価とし、それより古い終値しか無い年は空欄にする。
"""
import logging
from datetime import timedelta

from app.analysis_db import analysis_db_conn
from app.core.annual_trend import build_annual_trend
from app.edinet_documents import normalize_stock_code
from app.jquants_fins import forecast_inputs, latest_forecast

_PRICE_WINDOW_DAYS = 31

logger = logging.getLogger("stock-app")


def _table_exists(conn, name):
    row = conn.execute(
        "SELECT to_regclass(%s) AS reg", (f"public.{name}",)
    ).fetchone()
    return bool(row and row["reg"] is not None)


def _annual_periods(conn, code):
    if not _table_exists(conn, "edinet_financial_series"):
        return []
    rows = conn.execute(
        "SELECT period_end, accounting_standard, values,"
        " absent_items, segment_sales FROM edinet_financial_series"
        " WHERE stock_code = %s AND period_kind = 'annual'"
        " ORDER BY period_end",
        (normalize_stock_code(code),)).fetchall()
    return [dict(row) for row in rows][-10:]


def _forecast(conn, code):
    if not _table_exists(conn, "jquants_fins_summary"):
        return None
    row = latest_forecast(conn, code)
    if row is None:
        return None
    return forecast_inputs(row)


def _bar_closes(conn, code, periods):
    if not periods or not _table_exists(conn, "jquants_daily_bars"):
        return []
    rows = conn.execute(
        "SELECT bar_date, close FROM jquants_daily_bars"
        " WHERE stock_code = %s AND close IS NOT NULL"
        " AND bar_date >= %s AND bar_date <= %s"
        " ORDER BY bar_date",
        (normalize_stock_code(code),
         periods[0]["period_end"] - timedelta(
             days=_PRICE_WINDOW_DAYS),
         periods[-1]["period_end"])).fetchall()
    return [(row["bar_date"], float(row["close"])) for row in rows]


def _snapshot_closes(main_conn, code, periods):
    if not periods:
        return []
    rows = main_conn.execute(
        "SELECT snap_date, close_price FROM daily_snapshots"
        " WHERE code = %s AND close_price IS NOT NULL"
        " AND snap_date >= %s AND snap_date <= %s"
        " ORDER BY snap_date",
        (code,
         periods[0]["period_end"] - timedelta(
             days=_PRICE_WINDOW_DAYS),
         periods[-1]["period_end"])).fetchall()
    return [(row["snap_date"], float(row["close_price"]))
            for row in rows]


def _period_end_prices(periods, snapshot_closes, bar_closes):
    prices = {}
    for period in periods:
        end = period["period_end"]
        floor = end - timedelta(days=_PRICE_WINDOW_DAYS)
        for closes in (snapshot_closes, bar_closes):
            candidates = [price for day, price in closes
                          if floor <= day <= end]
            if candidates:
                prices[end] = candidates[-1]
                break
    return prices


def load_annual_trend(main_conn, code):
    """年次推移の表示データを返す。蓄積が無ければ空の系列。"""
    periods = []
    forecast = None
    bar_closes = []
    try:
        with analysis_db_conn() as conn:
            periods = _annual_periods(conn, code)
            forecast = _forecast(conn, code)
            bar_closes = _bar_closes(conn, code, periods)
    except Exception as e:
        # 解析用DBが読めない場合は年次推移だけ空にする。理由は
        # 画面に出さず、データがない場合の表示に寄せる。
        logger.warning(
            "annual trend load failed: %s", type(e).__name__)
        periods, forecast, bar_closes = [], None, []
    prices = _period_end_prices(
        periods, _snapshot_closes(main_conn, code, periods),
        bar_closes)
    return build_annual_trend(periods, forecast, prices)
