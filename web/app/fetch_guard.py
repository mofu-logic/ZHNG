"""取得の拒否判定と価格の妥当性チェック。

fetch_service.py から切り出した（Issue #441）。市場が開いて
いる・完了見込みが締切を超える場合は取得を開始せず、取得した
価格があり得ない値なら保存前に拒否する。判定だけを持ち、
保存や取得そのものは行わない。
"""
import re
from datetime import datetime, timedelta
from decimal import Decimal

from app.config import JST
from app.trading_calendar import (
    MARKET_CLOSE,
    MARKET_OPEN,
    _is_trading_day,
    _next_trading_day,
)


ESTIMATED_SECONDS_PER_CODE = 45
ESTIMATE_BUFFER = timedelta(hours=1)
REASON_MARKET_OPEN = (
    "市場が開いているため取得を開始しませんでした"
    "（取引時間 9:00〜15:30）"
)
# 完了見込み超過の理由は締切の日付を含むため固定文ではない。締切は
# 「開始時刻より後にある最初の取引日の 9:00」で、開始が取引日の
# 寄り付き前なら当日、引け後なら翌取引日になる。
_OVERRUN_REASON_RE = re.compile(
    r"完了見込みが \d{4}年\d{1,2}月\d{1,2}日 の 9:00 を超えるため"
    r"取得を開始しませんでした"
)
# 日付を含まない旧文言（「翌取引日」固定）で記録された run の note も
# 理由として拾えるように残す。
_LEGACY_OVERRUN_REASON = (
    "完了見込みが翌取引日の 9:00 を超えるため"
    "取得を開始しませんでした"
)


def overrun_reason(deadline_date):
    """完了見込み超過の理由文言。実際の締切日を入れて返す。"""
    return (
        f"完了見込みが {deadline_date.year}年{deadline_date.month}月"
        f"{deadline_date.day}日 の 9:00 を超えるため"
        "取得を開始しませんでした"
    )


def is_overrun_reason(reason):
    """reason が完了見込み超過の理由文言なら True。"""
    if not reason:
        return False
    return (
        _OVERRUN_REASON_RE.fullmatch(reason) is not None
        or reason == _LEGACY_OVERRUN_REASON
    )


def refusal_reason_from_note(note):
    """Return the fetch-refusal reason recorded in a run note, or None."""
    text = note or ""
    if REASON_MARKET_OPEN in text:
        return REASON_MARKET_OPEN
    m = _OVERRUN_REASON_RE.search(text)
    if m:
        return m.group(0)
    if _LEGACY_OVERRUN_REASON in text:
        return _LEGACY_OVERRUN_REASON
    return None


def _fetch_refusal(now, total, holidays):
    d = now.date()
    trading = _is_trading_day(d, holidays)
    if trading and MARKET_OPEN <= now.time() < MARKET_CLOSE:
        return REASON_MARKET_OPEN
    if trading and now.time() < MARKET_OPEN:
        deadline_date = d
    else:
        deadline_date = _next_trading_day(d, holidays)
    deadline = datetime.combine(deadline_date, MARKET_OPEN, tzinfo=JST)
    finish = now + timedelta(seconds=ESTIMATED_SECONDS_PER_CODE * total)
    if finish + ESTIMATE_BUFFER > deadline:
        return overrun_reason(deadline_date)
    return None


def _reject_price_equals_volume(price, fields):
    volume = fields.get("出来高")
    if volume is not None and price == volume:
        return "price equals volume"
    return None


def _reject_price_outside_day_range(price, fields):
    day_high = fields.get("高値")
    day_low = fields.get("安値")
    if (
        day_high is not None
        and day_low is not None
        and not day_low <= price <= day_high
    ):
        return "price outside the day range"
    return None


def _reject_move_vs_prev_close_exact(price, fields):
    """前日終値比の条件を Decimal で判定する候補経路用。
    float の price / prev_close - 1 は +30.0% ちょうどでも
    0.30000000000000004 になり誤って拒否するため、文字列経由の
    Decimal で厳密に > 0.30 を判定する。バッチ側の
    _quote_rejection の float 判定は従来どおり変えない。"""
    prev_close = fields.get("前日終値")
    if prev_close is not None and prev_close > 0:
        move = abs(Decimal(str(price)) / Decimal(str(prev_close)) - 1)
        if move > Decimal("0.30"):
            return "move vs previous close exceeds 30%"
    return None


def _price_plausibility_rejection(price, fields):
    """価格そのものの妥当性に関するガード条件（価格＝出来高・
    当日の高値安値の範囲外・前日終値比 ±30% 超）だけを判定し、
    理由を返す（妥当なら None）。始値・高値・安値・出来高の
    全欠落は、価格を使う経路でもそれらの値を保存・使用しない
    経路では対象外になるため、ここには含めない（#79 J1）。"""
    return (
        _reject_price_equals_volume(price, fields)
        or _reject_price_outside_day_range(price, fields)
        or _reject_move_vs_prev_close_exact(price, fields)
    )


def _quote_rejection(price, fields):
    """保存前ガード：パース結果が終値としてあり得ない場合に、その
    理由を返す（妥当なら None）。2026-11-27 の誤取得では、小数部の
    ある終値の代わりに出来高や前日終値がそのまま保存された。
    パース修正とは独立の最終防衛線として、あり得ない値は保存せず
    その銘柄を失敗として扱うため、fetch_all が保存前に呼ぶ。"""
    volume = fields.get("出来高")
    open_price = fields.get("始値")
    day_high = fields.get("高値")
    day_low = fields.get("安値")
    prev_close = fields.get("前日終値")
    rejection = _reject_price_equals_volume(price, fields)
    if rejection is not None:
        return rejection
    if (
        open_price is None
        and day_high is None
        and day_low is None
        and volume is None
    ):
        return "open/high/low/volume all missing"
    rejection = _reject_price_outside_day_range(price, fields)
    if rejection is not None:
        return rejection
    if (
        prev_close is not None
        and prev_close > 0
        and abs(price / prev_close - 1) > 0.30
    ):
        return "move vs previous close exceeds 30%"
    return None
