"""銘柄詳細「年次推移」の系列組み立て（Issue #948）。

EDINET財務系列の年次（最大10年）と会社予想1年分から、グラフと
数値表の系列を作る純粋関数。DBやHTTPには依存しない。

- 欠損年（系列自体が無い年・項目の行が無い年・値が示されて
  いない年）は None とし、棒・点を出さず折れ線を切る材料に
  する。数値表では「―」とする。
- 会社予想は実績の最終年より後の期だけを1年分置く。予想の
  無い系列もその年を None にして年の位置をそろえる。
- 自己資本の定義は edinet_indicators と同一（日本基準は
  株主資本＋評価・換算差額等、IFRSは親会社帰属持分）。
- 配当支払額・自己株式取得額は財務CFの支出（負値）の絶対額。
  自己株式取得の行が無い年は、財務CFが取れていれば実施なし
  として0円、取れていなければ欠損とする。
- 総還元性向は純利益が正の年だけ出し、負の年は空欄にする。
- PBR・時価総額は期末株価が取れる年だけ出す。
- セグメント名は蓄積した日本語名（#976）を出し、無い場合は
  推測で作らず汎用名（セグメント1…／その他）で出す。調整額は
  構成に入れない。
"""
from app.config import INDUSTRY_PALETTE
from app.formatting import fmt_price

# 金額単位の候補（大きい順）。最大値がしきい値以上ならその単位。
_MONEY_UNITS = (
    (1_000_000_000_000, "兆円"),
    (100_000_000, "億円"),
    (1_000_000, "百万円"),
    (10_000, "万円"),
    (1, "円"),
)

# 数値表の列（系列キー, 見出し, 形式）。形式は money（単位は
# グラフと共通）／pct／price／multiple。
_TABLE_COLUMNS = (
    ("sales", "売上高", "money:sales"),
    ("operating_income", "営業利益", "money:sales"),
    ("gross_margin", "粗利率（%）", "pct"),
    ("operating_margin", "営業利益率（%）", "pct"),
    ("net_margin", "純利益率（%）", "pct"),
    ("operating_cf", "営業CF", "money:cashflow"),
    ("investing_cf", "投資CF", "money:cashflow"),
    ("financing_cf", "財務CF", "money:cashflow"),
    ("fcf", "FCF", "money:cashflow"),
    ("dividend_per_share", "1株配当（円）", "price"),
    ("eps", "EPS（円）", "price"),
    ("dividends_paid", "配当支払額", "money:total_return"),
    ("treasury_purchase", "自己株式取得額", "money:total_return"),
    ("total_return_ratio", "総還元性向（%）", "pct"),
    ("roa", "ROA（%）", "pct"),
    ("roe", "ROE（%）", "pct"),
    ("doe", "DOE（%）", "pct"),
    ("cash", "現金・現金同等物", "money:cash"),
    ("bps", "BPS（円）", "price"),
    ("equity_ratio", "自己資本比率（%）", "pct"),
    ("current_ratio", "流動比率（%）", "pct"),
    ("pbr", "PBR（倍）", "multiple"),
    ("market_cap", "時価総額", "money:market"),
)

# グラフごとの金額単位を決める系列の束。
_UNIT_GROUPS = {
    "sales": ("sales", "operating_income"),
    "cashflow": ("operating_cf", "investing_cf", "financing_cf",
                 "fcf"),
    "total_return": ("dividends_paid", "treasury_purchase"),
    "cash": ("cash",),
    "market": ("market_cap",),
}


def _value(period, key):
    if period is None:
        return None
    values = period.get("values") or {}
    if key in (period.get("absent_items") or []) \
            or key not in values or values[key] is None:
        return None
    return float(values[key])


def _equity(period):
    shareholders = _value(period, "shareholders_equity")
    if shareholders is None:
        return None
    if period.get("accounting_standard") == "ifrs":
        return shareholders
    oci = _value(period, "valuation_and_translation_adjustments")
    if oci is None:
        return None
    return shareholders + oci


def _shares_outstanding(period):
    issued = _value(period, "issued_shares")
    treasury = _value(period, "treasury_shares")
    if issued is None or treasury is None:
        return None
    shares = issued - treasury
    return shares if shares > 0 else None


def _ratio(numerator, denominator):
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator * 100


def _outflow(period, key):
    value = _value(period, key)
    return abs(value) if value is not None else None


def _treasury_purchase(period):
    value = _outflow(period, "treasury_stock_purchase")
    if value is not None:
        return value
    # 行なし年は、財務CF合計が取れていれば実施なし（0円）。
    if _value(period, "financing_cash_flow") is not None:
        return 0.0
    return None


def _period_series(period, price):
    sales = _value(period, "net_sales")
    operating = _value(period, "operating_income")
    profit = _value(period, "profit_attributable_to_owners")
    equity = _equity(period)
    shares = _shares_outstanding(period)
    operating_cf = _value(period, "operating_cash_flow")
    investing_cf = _value(period, "investing_cash_flow")
    dividends_paid = _outflow(period, "dividends_paid")
    treasury = _treasury_purchase(period)
    total_assets = _value(period, "total_assets")
    current_liabilities = _value(period, "current_liabilities")
    bps = equity / shares if equity is not None \
        and equity > 0 and shares is not None else None
    total_return = None
    if dividends_paid is not None and treasury is not None \
            and profit is not None and profit > 0:
        total_return = (dividends_paid + treasury) / profit * 100
    return {
        "sales": sales,
        "operating_income": operating,
        "gross_margin": _ratio(
            _value(period, "gross_profit"), sales),
        "operating_margin": _ratio(operating, sales),
        "net_margin": _ratio(profit, sales),
        "operating_cf": operating_cf,
        "investing_cf": investing_cf,
        "financing_cf": _value(period, "financing_cash_flow"),
        "fcf": operating_cf + investing_cf
        if operating_cf is not None and investing_cf is not None
        else None,
        "dividend_per_share": _value(period, "dividend_per_share"),
        "eps": _value(period, "basic_eps"),
        "dividends_paid": dividends_paid,
        "treasury_purchase": treasury,
        "total_return_ratio": total_return,
        "roa": _ratio(profit, total_assets)
        if total_assets is not None and total_assets > 0 else None,
        "roe": _ratio(profit, equity)
        if equity is not None and equity > 0 else None,
        "doe": _ratio(dividends_paid, equity)
        if equity is not None and equity > 0 else None,
        "cash": _value(period, "cash_and_cash_equivalents"),
        "bps": bps,
        "equity_ratio": _ratio(equity, total_assets)
        if total_assets is not None and total_assets > 0 else None,
        "current_ratio": _ratio(
            _value(period, "current_assets"), current_liabilities)
        if current_liabilities is not None
        and current_liabilities > 0 else None,
        "pbr": price / bps if price is not None and bps else None,
        "market_cap": price * shares
        if price is not None and shares is not None else None,
    }


def _label(period_end):
    return f"{period_end.year}年{period_end.month}月期"


def _aligned_periods(periods):
    """欠けた年を空の期間で埋め、年が連続する系列にする。"""
    if not periods:
        return []
    by_key = {(p["period_end"].year, p["period_end"].month): p
              for p in periods}
    first = periods[0]["period_end"]
    last = periods[-1]["period_end"]
    aligned = []
    for year in range(first.year, last.year + 1):
        period = by_key.get((year, last.month))
        if period is None:
            try:
                period_end = last.replace(year=year)
            except ValueError:  # 2月29日期末の平年
                period_end = last.replace(year=year, day=28)
            period = {"period_end": period_end,
                      "values": {}, "absent_items": []}
        aligned.append(period)
    return aligned


def _money_unit(values):
    peak = max((abs(v) for v in values if v is not None), default=0)
    for divisor, label in _MONEY_UNITS:
        if peak >= divisor:
            return {"label": label, "divisor": divisor}
    return {"label": "円", "divisor": 1}


def _fmt_money(value, unit):
    if value is None:
        return "―"
    scaled = value / unit["divisor"]
    text = f"{scaled:,.1f}"
    if text.endswith(".0"):
        text = text[:-2]
    return text


def _fmt_cell(value, form, units):
    if value is None:
        return "―"
    if form.startswith("money:"):
        return _fmt_money(value, units[form.split(":", 1)[1]])
    if form == "pct":
        return f"{value:.1f}"
    if form == "multiple":
        return f"{value:.2f}"
    return fmt_price(value)


def _segment(periods):
    """最新年度のセグメント構成。無ければ None。"""
    for period in reversed(periods):
        segment = period.get("segment_sales")
        if not segment:
            continue
        rows = [r for r in segment.get("segments") or []
                if r.get("kind") in ("reportable", "other")
                and r.get("external_sales") is not None]
        if not rows:
            continue
        total = segment.get("total_external_sales")
        if total is None:
            total = sum(r["external_sales"] for r in rows)
        unit = _money_unit([r["external_sales"] for r in rows])
        named = []
        reportable = 0
        for row in rows:
            if row["kind"] == "other":
                name = "その他"
                color = INDUSTRY_PALETTE[-1]
            else:
                reportable += 1
                name = row.get("name") or f"セグメント{reportable}"
                color = INDUSTRY_PALETTE[
                    (reportable - 1) % (len(INDUSTRY_PALETTE) - 1)]
            share = row["external_sales"] / total * 100 if total else None
            named.append({
                "name": name,
                "value": row["external_sales"],
                "value_text": _fmt_money(row["external_sales"], unit)
                + unit["label"],
                "share_text": f"{share:.1f}%" if share is not None
                else "―",
                "color": color,
            })
        return {
            "period_label": _label(period["period_end"]),
            "unit": unit,
            "rows": named,
        }
    return None


def build_annual_trend(periods, forecast, prices):
    """年次推移の表示データ（ラベル・系列・単位・表・セグメント）。

    periods は period_end 昇順の年次系列、forecast は会社予想
    （period_end・sales・operating_income・eps・dividend_annual、
    無ければ None）、prices は {期末日: 期末株価}。
    """
    aligned = _aligned_periods(periods)
    labels = [_label(p["period_end"]) for p in aligned]
    rows = [_period_series(p, (prices or {}).get(p["period_end"]))
            for p in aligned]
    forecast_index = None
    if forecast and forecast.get("period_end") is not None and (
            not aligned
            or forecast["period_end"] > aligned[-1]["period_end"]):
        # 予想の期まで年が飛ぶ場合は、間の年を空欄でそろえる。
        if aligned:
            last = aligned[-1]["period_end"]
            for year in range(last.year + 1,
                              forecast["period_end"].year):
                try:
                    period_end = last.replace(year=year)
                except ValueError:
                    period_end = last.replace(year=year, day=28)
                labels.append(_label(period_end))
                rows.append({key: None for key, _t, _f
                             in _TABLE_COLUMNS})
        forecast_index = len(labels)
        labels.append(_label(forecast["period_end"]))
        empty = {key: None for key, _label_text, _form
                 in _TABLE_COLUMNS}
        empty.update({
            "sales": _forecast_value(forecast, "sales"),
            "operating_income": _forecast_value(
                forecast, "operating_income"),
            "dividend_per_share": _forecast_value(
                forecast, "dividend_annual"),
            "eps": _forecast_value(forecast, "eps"),
        })
        rows.append(empty)
    series = {key: [row[key] for row in rows]
              for key, _label_text, _form in _TABLE_COLUMNS}
    units = {group: _money_unit(
        [v for key in keys for v in series[key]])
        for group, keys in _UNIT_GROUPS.items()}
    columns = []
    for key, label, form in _TABLE_COLUMNS:
        if form.startswith("money:"):
            unit = units[form.split(":", 1)[1]]
            label = f"{label}（{unit['label']}）"
        columns.append({"key": key, "label": label})
    table_rows = [{
        "label": labels[i],
        "forecast": i == forecast_index,
        "cells": [_fmt_cell(row[key], form, units)
                  for key, _label_text, form in _TABLE_COLUMNS],
    } for i, row in enumerate(rows)]
    return {
        "labels": labels,
        "forecast_index": forecast_index,
        "series": series,
        "units": units,
        "segment": _segment(aligned),
        "table": {"columns": columns, "rows": table_rows},
        "palette": list(INDUSTRY_PALETTE),
    }


def _forecast_value(forecast, key):
    value = forecast.get(key)
    return float(value) if value is not None else None
