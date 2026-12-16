"""予想から計算できる指標を文脈へ渡すための組み立て（#489）。

J-Quants最新予想（会社予想、開示日・12週間遅延を明示）から
予想PER・予想配当性向・予想営業利益率・予想の前年比成長率を
プログラムで計算する。実績はEDINETを正、予想はJ-Quantsを正とし、
配当予想の正はYahoo取得値で、J-Quantsの配当を使う場合は参考で
ある旨を明示する。入力が欠ける指標は不足／算出不可として理由
付きで明示し、値を捏造しない。DBやネットワークには依存しない。
"""
import math
from datetime import date

from app.core.ai_context_indicator_common import (
    date_text, dividend_value, millions, missing_line, period_end,
    period_value, price_missing, price_note, price_value, yen)

def _fvalue(ctx, key):
    """予想の項目値。予想なし・未開示・非有限は None。"""
    forecast = ctx["forecast"] or {}
    value = forecast.get(key)
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _forecast_missing(ctx, item):
    """予想の入力が欠ける理由。item は「EPS」「売上高」等の項目名。"""
    if ctx["forecast"] is None:
        if ctx["forecast_reason"]:
            return (f"業績予想を取得できないため予想{item}が"
                    f"不足しています（理由: {ctx['forecast_reason']}）")
        return f"予想{item}が文脈に無いため算出できません"
    return f"予想{item}が未開示のため算出できません"


def _forecast_note(ctx):
    """予想であること・対象期間・開示日・出典・遅延の注記。"""
    forecast = ctx["forecast"] or {}
    label = forecast.get("label") or "会社予想"
    start = date_text(forecast.get("period_start"))
    end = date_text(forecast.get("period_end"))
    disc = date_text(forecast.get("disc_date"))
    return (f"会社予想（{label}、対象期間: {start}〜{end}、"
            f"開示日: {disc}、出典: J-Quants、無料枠は12週間遅延の"
            "ため開示日から12週間以内の修正開示は未反映の可能性あり）")


def _forecast_eps(ctx):
    """予想EPSと、欠ける／0以下の場合の不足行の理由。"""
    eps = _fvalue(ctx, "eps")
    if eps is None:
        return None, _forecast_missing(ctx, "EPS")
    if eps <= 0:
        return None, (f"予想EPSが0以下（{yen(eps)}）のため"
                      "比率に意味がありません")
    return eps, None


def forecast_per_line(ctx):
    price = price_value(ctx)
    eps, eps_reason = _forecast_eps(ctx)
    reasons = []
    if price is None:
        reasons.append(price_missing())
    if eps_reason is not None:
        reasons.append(eps_reason)
    if reasons:
        kind = "算出不可" if eps is None and _fvalue(
            ctx, "eps") is not None and price is not None else "不足"
        return missing_line("予想PER", reasons, kind=kind)
    return (f"- 予想PER: {price / eps:.2f}倍"
            f"（現在値 {yen(price)} ÷ 予想EPS {yen(eps)}。"
            f"{price_note(ctx)}、{_forecast_note(ctx)}）")


def _payout_dividend(ctx):
    """予想配当性向に使う配当（値, 注記）。使えなければ (None, 理由)。

    当期予想では配当予想の正であるYahoo取得の1株配当を使い、無い
    場合はJ-Quants年間配当予想を参考として使う。翌期予想では
    Yahoo値の対象期間が一致するか確認できないため、同期間の
    J-Quants参考値だけを使う（#489）。
    """
    forecast = ctx["forecast"] or {}
    yahoo = dividend_value(ctx)
    if yahoo is not None and yahoo < 0:
        yahoo = None
    reference = _fvalue(ctx, "dividend_annual")
    if reference is not None and reference < 0:
        reference = None
    next_year = forecast.get("label") == "翌期予想"
    if not next_year and yahoo is not None:
        source = (ctx["dividend"] or {}).get("source") or "配当マスタ"
        return yahoo, (f"1株配当（会社予想） {yen(yahoo)}"
                       "（配当予想の正であるYahoo取得値、"
                       f"{source}。Yahoo取得値の対象期間は明示されて"
                       "いないため、当期予想と同期間の配当として計算）")
    if reference is not None:
        disc = date_text(forecast.get("dividend_disc_date")
                          or forecast.get("disc_date"))
        why = ("翌期予想でYahoo取得値の対象期間が一致するか"
               "確認できない" if next_year
               else "Yahoo取得の1株配当が無い")
        return reference, (
            f"年間配当予想（参考） {yen(reference)}"
            f"（J-Quants、配当予想の開示日: {disc}。"
            f"配当予想の正はYahoo取得値だが、{why}ため参考値を使用）")
    if next_year:
        return None, ("翌期予想と同期間の年間配当予想（参考）が無く、"
                      "Yahoo取得値の対象期間も確認できないため"
                      "算出できません")
    return None, ("1株配当（会社予想）も年間配当予想（参考）も"
                  "無いため算出できません")


def forecast_payout_line(ctx):
    eps, eps_reason = _forecast_eps(ctx)
    dividend, dividend_note = _payout_dividend(ctx)
    reasons = []
    if dividend is None:
        reasons.append(dividend_note)
    if eps_reason is not None:
        reasons.append(eps_reason)
    if reasons:
        kind = "算出不可" if eps is None and _fvalue(
            ctx, "eps") is not None and dividend is not None else "不足"
        return missing_line("予想配当性向", reasons, kind=kind)
    return (f"- 予想配当性向: {dividend / eps * 100:.2f}%"
            f"（{dividend_note} ÷ 予想EPS {yen(eps)}。"
            f"{_forecast_note(ctx)}）")


def forecast_margin_line(ctx):
    sales = _fvalue(ctx, "sales")
    op = _fvalue(ctx, "operating_income")
    reasons = []
    if op is None:
        reasons.append(_forecast_missing(ctx, "営業利益"))
    if sales is None:
        reasons.append(_forecast_missing(ctx, "売上高"))
    if reasons:
        return missing_line("予想営業利益率", reasons)
    if sales <= 0:
        return missing_line(
            "予想営業利益率",
            [f"予想売上高が0以下（{millions(sales)}）のため"
             "比率に意味がありません"], kind="算出不可")
    return (f"- 予想営業利益率: {op / sales * 100:.2f}%"
            f"（予想営業利益 {millions(op)} ÷ "
            f"予想売上高 {millions(sales)}。"
            f"{_forecast_note(ctx)}）")


def _prior_actual(ctx):
    """予想の対象期間の直前期間のEDINET実績と、無い場合の理由。

    直前期間は、期末が予想の対象期間の開始日の直前（45日以内）に
    ある年度系列の期間とする。期間の長さが予想と大きく違う場合や
    単体の実績は、連結の会社予想と比較できないため使わない。
    """
    forecast = ctx["forecast"] or {}
    start = forecast.get("period_start")
    if not isinstance(start, date):
        return None, ("予想の対象期間が不明なため直前期間の実績を"
                      "特定できず前年比は算出できません")
    if not ctx["periods"]:
        return None, ("EDINET財務系列の実績が無いため前年比は"
                      "算出できません")
    candidates = [
        p for p in ctx["periods"]
        if isinstance(p.get("period_end"), date)
        and 1 <= (start - p["period_end"]).days <= 45]
    if not candidates:
        return None, ("予想の対象期間の直前期間の実績（EDINET）が"
                      "無いため前年比は算出できません")
    prior = max(candidates, key=lambda p: p["period_end"])
    if prior.get("basis") == "non_consolidated":
        return None, ("直前期間の実績が単体のため連結の会社予想と"
                      "比較できず前年比は算出できません")
    end = forecast.get("period_end")
    prior_start = prior.get("period_start")
    if isinstance(end, date) and isinstance(prior_start, date):
        forecast_days = (end - start).days
        prior_days = (prior["period_end"] - prior_start).days
        if abs(forecast_days - prior_days) > 7:
            return None, ("予想の対象期間の長さが直前期間と異なる"
                          "ため前年比は算出できません")
    return prior, None


def forecast_growth_line(ctx, label, forecast_key, item, actual_key,
                          unit="millions"):
    forecast_value = _fvalue(ctx, forecast_key)
    if forecast_value is None:
        return missing_line(label, [_forecast_missing(ctx, item)])
    prior, reason = _prior_actual(ctx)
    if prior is None:
        return missing_line(label, [reason])
    actual = period_value(prior, actual_key)
    if actual is None:
        return missing_line(
            label,
            [f"直前期間の{item}（実績）が無いため算出できません"])
    if actual <= 0:
        return missing_line(
            label,
            [f"直前期間の{item}（実績）が0以下のため成長率に"
             "意味がありません"], kind="算出不可")
    fmt = yen if unit == "yen" else millions
    growth = (forecast_value - actual) / actual * 100
    return (f"- {label}（前年比）: {growth:+.2f}%"
            f"（予想{item} {fmt(forecast_value)} ÷ "
            f"直前期間の{item}（実績） {fmt(actual)}"
            f"（期末 {period_end(prior)}、出典: EDINET財務系列）"
            f" − 1。{_forecast_note(ctx)}）")
