"""計算済み指標（実績・予想）で共用する入力の取り出しと整形。

ai_context_indicators（実績指標と節の組み立て）と
ai_context_forecast_indicators（予想指標）が共用する。DBや
ネットワークには依存しない純粋な関数だけを置く。
"""
from datetime import date, datetime
from decimal import Decimal

from app.formatting import fmt_price
from app.timezones import JST


# ---------------------------------------------------------------- 入力

def period_value(period, key):
    """期間の項目値。行なし・「－」・キー無しは欠けたものとして None。"""
    if period is None or key in (period.get("absent_items") or []):
        return None
    values = period.get("values") or {}
    if key not in values or values[key] is None:
        return None
    return float(values[key])


def price_value(ctx):
    price = ctx["price"] or {}
    value = price.get("value")
    if value is None or float(value) <= 0:
        return None
    return float(value)


def dividend_value(ctx):
    dividend = ctx["dividend"] or {}
    value = dividend.get("value")
    return None if value is None else float(value)


def missing_line(label, reasons, kind="不足"):
    return f"- {label}: {kind}（{'、'.join(reasons)}）"


def price_missing():
    return "現在値が無い（または0以下）ため算出できません"


# ---------------------------------------------------------------- 整形

def yen(value):
    return f"{fmt_price(value)}円"


def millions(value):
    amount = (Decimal(str(value)) / Decimal(1_000_000)).normalize()
    return f"{amount:,f}百万円"


def shares(value):
    # 端数のある口数（REIT等）を切り捨てない（#523修正）。
    return f"{Decimal(str(value)).normalize():,f}株"


def date_text(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(JST)
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10] if value else "不明"


def period_end(period):
    return date_text(period.get("period_end")) if period else "不明"


def price_note(ctx):
    price = ctx["price"] or {}
    as_of = price.get("as_of")
    source = price.get("source") or "現在値"
    if as_of is None:
        return (f"現在値の時点（取得日時）: 不明"
                f"（取得日時が取れていません、{source}）")
    if isinstance(as_of, datetime):
        if as_of.tzinfo is not None:
            as_of = as_of.astimezone(JST)
        text = as_of.isoformat(sep=" ", timespec="seconds")
    else:
        text = date_text(as_of)
    return f"現在値の時点（取得日時）: {text}（{source}）"
