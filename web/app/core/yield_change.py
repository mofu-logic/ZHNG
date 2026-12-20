"""前日比・配当利回り・優待込み利回りの計算式（Issue #586）。

全画面で同じ式を使うため、計算式はここ1か所に置く。Python 側の
表示計算と、ソート・フィルタ用の SQL 式の両方をここで定義し、
画面ごとに式を書き直さない。

前提（合意済み仕様）:
- 前日比は現在値（current_prices＝終値のある直近行）と、その銘柄の
  最新スナップショット行の prev_close で計算する。prev_close が
  無い銘柄は前日比なしとし、前日行の終値で代用しない（取得側が
  分割等で調整した prev_close をそのまま使う）。
- 配当利回りは保存された dividend_yield に依存せず、最新開示の
  1株配当÷現在値（買値ベースは平均取得単価）で都度計算する。
- 配当予想が無い（None）銘柄の配当利回りは None（表示は「―」、
  平均から除外）。配当予想0円は 0.0（0.00%）。
- 優待込み利回りの前提株数は保有合計株数（保有が無ければ100株）。
  配当が無く優待だけある場合は配当0として計算し、配当も優待も
  無い場合は None とする。

単位: Python 側の利回りは割合（0.05 = 5%）、前日比の率は % 単位
（5.0 = 5%）。SQL 側は percent=True で % 単位の式も作れる
（候補・データ更新画面の表示単位に合わせるため）。
"""


def premise_shares(total_shares):
    """優待込み利回りの前提株数。保有合計株数、無ければ100株。"""
    return total_shares if total_shares else 100


def price_change(price, prev_close):
    """(前日比の円, 前日比の%) を返す。計算できなければ (None, None)。

    price は現在値、prev_close は最新スナップショット行の
    prev_close。どちらかが無い（prev_close が0を含む）場合は
    前日比なしとする。
    """
    if price is None or not prev_close:
        return None, None
    change = float(price) - float(prev_close)
    return change, change / float(prev_close) * 100


def dividend_yield(dividend, price):
    """配当利回り（割合）。配当予想が無い・価格が無い場合は None。

    配当予想0円は 0.0。price には現在値のほか、買値ベースでは
    平均取得単価を渡す。
    """
    if dividend is None or not price:
        return None
    return float(dividend) / float(price)


def dividend_yield_pct(dividend, price):
    """配当利回り（%単位）。計算できなければ None。"""
    value = dividend_yield(dividend, price)
    return None if value is None else value * 100


def benefit_yield(dividend, benefit_value, price, total_shares):
    """優待込み利回り（割合）。

    （1株配当×前提株数＋優待体感額）÷（現在値×前提株数）。
    前提株数は保有合計株数（保有が無ければ100株）。配当が無く
    優待だけある場合は配当0として計算し、配当も優待も無い場合と
    現在値が無い場合は None。
    """
    if not price:
        return None
    if dividend is None and not benefit_value:
        return None
    shares = premise_shares(total_shares)
    return (
        (float(dividend or 0) * shares + float(benefit_value or 0))
        / (float(price) * shares)
    )


# ------------------------------------------------------------- SQL 式
# ソート・フィルタはサーバ側（DB）で行うため、上の式と同じ意味の
# SQL 式もここに置く。引数は列名などの SQL 式の文字列。

def premise_shares_sql(total_shares_expr):
    """前提株数の SQL 式（保有合計株数、無ければ100株）。"""
    return f"COALESCE(NULLIF({total_shares_expr}, 0), 100)"


def price_change_pct_sql(price_expr, prev_close_expr):
    """前日比（%単位）の SQL 式。計算できない行は NULL。"""
    return (
        f"(CASE WHEN {price_expr} IS NOT NULL"
        f" AND {prev_close_expr} IS NOT NULL"
        f" AND {prev_close_expr} <> 0"
        f" THEN ({price_expr} - {prev_close_expr})"
        f" / {prev_close_expr} * 100 END)"
    )


def dividend_yield_sql(dividend_expr, price_expr, *, percent=False):
    """配当利回りの SQL 式。配当予想・価格が無い行は NULL。

    既定は割合（0.05 = 5%）、percent=True で % 単位。
    """
    scale = " * 100" if percent else ""
    return (
        f"(CASE WHEN {dividend_expr} IS NOT NULL"
        f" AND {price_expr} IS NOT NULL AND {price_expr} <> 0"
        f" THEN {dividend_expr} / {price_expr}{scale} END)"
    )


def benefit_yield_sql(dividend_expr, benefit_expr, price_expr,
                      shares_expr):
    """優待込み利回り（割合）の SQL 式。

    shares_expr は前提株数の式（premise_shares_sql の結果）。
    配当も優待も無い行と現在値が無い行は NULL。配当が無く優待
    だけある行は配当0として計算する。
    """
    return (
        f"(CASE WHEN {price_expr} IS NOT NULL AND {price_expr} <> 0"
        f" AND ({dividend_expr} IS NOT NULL"
        f" OR COALESCE({benefit_expr}, 0) <> 0)"
        f" THEN (COALESCE({dividend_expr}, 0) * {shares_expr}"
        f" + COALESCE({benefit_expr}, 0))"
        f" / ({price_expr} * {shares_expr}) END)"
    )
