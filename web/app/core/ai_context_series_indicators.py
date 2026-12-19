"""系列から計算できる指標を文脈へ渡すための組み立て（#535）。

単年度の値ではなく、株式相場表の日次データ・配当履歴系列・
EDINET財務系列の複数年度から決定的に作れる指標（20日平均
売買代金・DOE年次系列・配当の増減年数・EPS増加年度数）を
プログラムで計算し、定義・対象期間・出典付きで1指標1行に
組み立てる。入力が欠ける指標は値を捏造せず不足／対象外として
理由付きで明示する。DBやネットワークには依存しない。

DOEの定義は期末株主資本ベース（年間1株配当（特別配当込み、
各期の有報の当期の値）×発行済株式総数（自己株式を含む、期末）
÷期末株主資本）とする。各期の値同士で水準をそろえるため、株式
分割を跨いでも分割前の年度だけ分割倍率分ずれない（分割調整済み
系列の1株配当に当時の株数を掛けない）。ROEが期末株主資本
ベースである既存の型とそろえ、配当金支払額（CF）は支払時期が
配当の帰属年度とずれるため使わない（#535で判断）。
"""
from datetime import date

from app.core.ai_context_indicator_common import (
    date_text, missing_line, period_value)
from app.core.ai_dividend_history import build_dividend_history
from app.edinet_financial_items import DIVIDEND_ITEM_KEYS

_ANNUAL_DIVIDEND = DIVIDEND_ITEM_KEYS[0]
# 売買代金の対象営業日数。入力収集（ai_context）の取得件数と
# 共用し、件数の出所をここ1つにする。
TRADING_DAYS = 20


def trading_value_line(ctx):
    """直近20営業日の終値×出来高の平均（日ごとの積の平均）。"""
    usable = sorted(
        (row for row in ctx["trading_days"] or []
         if row.get("close_price") is not None
         and row.get("volume") is not None),
        key=lambda row: date_text(row.get("snap_date")))
    if len(usable) < TRADING_DAYS:
        return missing_line(
            f"{TRADING_DAYS}日平均売買代金",
            [f"終値と出来高のそろう営業日が{len(usable)}日分しか無く、"
             f"必要な{TRADING_DAYS}営業日に満たないため"
             "算出できません"])
    latest = usable[-TRADING_DAYS:]
    average = sum(float(row["close_price"]) * float(row["volume"])
                  for row in latest) / TRADING_DAYS
    return (f"- {TRADING_DAYS}日平均売買代金: {average:,.0f}円"
            f"（直近{TRADING_DAYS}営業日"
            f"（{date_text(latest[0]['snap_date'])}〜"
            f"{date_text(latest[-1]['snap_date'])}）の日ごとの"
            "終値×出来高の平均。出典: 株式相場表の日次データ）")


def _dividend_history(ctx):
    """配当履歴系列と、作れない場合の不足理由・種別を返す。"""
    periods = ctx["periods"]
    if not periods:
        return [], "EDINET財務系列が無いため配当履歴が不足しています", "不足"
    if not any(period.get("dividend_window") for period in periods):
        return [], ("配当履歴のデータが不足しています（旧形式の"
                    "キャッシュのため、再抽出が必要です）"), "不足"
    history = build_dividend_history(periods)
    if not history:
        return [], ("配当の行が無いため対象外です"
                    "（REIT等、様式が異なる銘柄）"), "対象外"
    return history, None, None


def _dividend_value(entry):
    """系列1年度分の年間配当。行なし・無配（「－」）は None。"""
    if _ANNUAL_DIVIDEND in entry["absent_items"]:
        return None
    return entry[_ANNUAL_DIVIDEND]


def _period_dividend(period):
    """その期の有報の当期の年間配当。行なし・無配は None。

    配当履歴系列（分割調整済み水準）ではなく各期の窓の当期の値を
    使うことで、同じ期の発行済株式総数と水準がそろう。
    """
    for entry in period.get("dividend_window") or []:
        if entry.get("years_ago") == 0:
            return _dividend_value(entry)
    return None


def doe_line(ctx):
    """DOE（株主資本配当率）の年次系列（期末株主資本ベース）。"""
    _history, reason, kind = _dividend_history(ctx)
    if reason is not None:
        return missing_line("DOE（株主資本配当率）", [reason], kind=kind)
    # 同じ決算期が重なった場合は後の期間を優先し、決算期順に出す。
    periods = {(period["period_end"].year, period["period_end"].month):
               period for period in ctx["periods"]}
    values = []
    for period in sorted(periods.values(),
                         key=lambda period: period["period_end"]):
        dps = _period_dividend(period)
        equity = period_value(period, "shareholders_equity")
        shares = period_value(period, "issued_shares")
        if dps is None or equity is None or shares is None \
                or equity <= 0 or shares <= 0:
            continue
        values.append(
            f"{period['period_end'].isoformat()} "
            f"{dps * shares / equity * 100:.2f}%")
    if not values:
        return missing_line(
            "DOE（株主資本配当率）",
            ["配当と株主資本・発行済株式総数が"
             "そろう年度が無いため算出できません"])
    return (f"- DOE（株主資本配当率）: {'、'.join(values)}"
            "（年間1株配当（特別配当込み、各期の有報の当期の値）×"
            "発行済株式総数（自己株式を含む、期末）÷期末株主資本"
            "×100、期末株主資本ベース。各期の値同士で水準を"
            "そろえるため株式分割を跨いでも段差にならない。"
            "配当と株主資本・"
            "発行済株式総数がそろう年度のみ。出典: EDINET）")


def dividend_change_line(ctx):
    """配当履歴全体の増配・減配・横ばい・無配の年数と直近の減配。

    系列は窓を繋いだ連続した年度列のため、隣り合う要素同士が
    前年比較になる。無配（「－」）は無配年数に数えて比較には
    入れず（0と断定しない）、行なしはどちらにも入れない。
    """
    history, reason, kind = _dividend_history(ctx)
    if reason is not None:
        return missing_line("配当の増減年数", [reason], kind=kind)
    counts = {"増配": 0, "減配": 0, "横ばい": 0, "無配": 0}
    latest_cut = None
    for entry in history:
        if _ANNUAL_DIVIDEND not in entry["absent_items"] \
                and entry[_ANNUAL_DIVIDEND] is None:
            counts["無配"] += 1
    for prior, current in zip(history, history[1:]):
        prior_value = _dividend_value(prior)
        current_value = _dividend_value(current)
        if prior_value is None or current_value is None:
            continue
        # 配当は円銭単位のため、分割調整で生じた端数は
        # 表示と同じ小数2桁へ丸めてから比べる。
        diff = round(current_value, 2) - round(prior_value, 2)
        if diff > 0:
            counts["増配"] += 1
        elif diff < 0:
            counts["減配"] += 1
            latest_cut = current["period_end"]
        else:
            counts["横ばい"] += 1
    cut_text = latest_cut.isoformat() if latest_cut else "なし"
    return (f"- 配当の増減年数: 増配{counts['増配']}年、"
            f"減配{counts['減配']}年、横ばい{counts['横ばい']}年、"
            f"無配{counts['無配']}年"
            f"（直近の減配: {cut_text}、対象期間: "
            f"{history[0]['period_end'].isoformat()}〜"
            f"{history[-1]['period_end'].isoformat()}"
            f"（{len(history)}年分）。年間配当（特別配当込み、"
            "分割調整済み水準）の前年比較。出典: EDINET）")


def _eps_comparable(prior, current):
    """前年度と比べられる組み合わせかどうか（EPS増加年度数用）。"""
    prior_end = prior.get("period_end")
    current_end = current.get("period_end")
    return (
        prior.get("basis") == current.get("basis")
        and prior.get("accounting_standard")
        == current.get("accounting_standard")
        and isinstance(prior_end, date)
        and isinstance(current_end, date)
        and 300 <= (current_end - prior_end).days <= 430)


def eps_increase_line(ctx):
    """基本EPSが前年度を超えた年数（分割調整は行わない）。"""
    periods = ctx["periods"]
    increases = 0
    target = 0
    for prior, current in zip(periods, periods[1:]):
        prior_eps = period_value(prior, "basic_eps")
        current_eps = period_value(current, "basic_eps")
        if prior_eps is None or current_eps is None \
                or not _eps_comparable(prior, current):
            continue
        target += 1
        if current_eps > prior_eps:
            increases += 1
    if target == 0:
        reason = ("EDINET財務系列が無いためEPSが不足しています"
                  if not periods else
                  "前年度と比較できる年度が無いため算出できません"
                  "（EPSが無い年・期間が飛んだ年・連結／単体や"
                  "会計基準が変わった年は比較に入れません）")
        return missing_line("EPS増加年度数", [reason])
    return (f"- EPS増加年度数: 前年超え{increases}年"
            f"（対象{target}年、対象期間: "
            f"{date_text(periods[0].get('period_end'))}〜"
            f"{date_text(periods[-1].get('period_end'))}。"
            "基本EPSが前年度を超えた年数。各期の有報のEPSを"
            "そのまま使用し、分割調整は未調整。出典: EDINET）")
