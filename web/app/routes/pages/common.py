"""画面共通のヘルパー（pages サブパッケージ）。

複数の画面や画面外（main.py／routes/holdings.py）から使う
ヘルパーだけをここに置く。画面が1つだけ使うヘルパーは
その画面のモジュールに置く。
"""
from datetime import timedelta


def _dividend_value(row):
    """1株配当を返す。dividend_auto を優先し、無ければ
    dividend_forecast、どちらも無ければ 0（Issue #327 の統一規則）。
    """
    value = row["dividend_auto"]
    if value is None:
        value = row["dividend_forecast"]
    return float(value) if value is not None else 0.0


def _prev_trading_date(d, prev_snap_date):
    if prev_snap_date:
        return prev_snap_date
    # Fallback until two snapshot dates have accumulated: step back over
    # weekends only (exchange holidays are not accounted for).
    cur = d - timedelta(days=1)
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur
