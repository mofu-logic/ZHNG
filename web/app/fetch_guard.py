"""取得の拒否判定と価格の妥当性チェック。

fetch_service.py から切り出した（Issue #441）。市場が開いて
いる場合は取得を開始せず（日経平均の途中値を終値として保存
しないため）、候補登録で使う価格があり得ない値なら保存前に
拒否する。判定だけを持ち、保存や取得そのものは行わない。

完了見込み超過の拒否は、銘柄ごとの待ち時間が無くなったため
廃止した（#502）。過去の run に記録された理由文を読むための
判定だけ残す。
"""
import re
from decimal import Decimal

from app.trading_calendar import MARKET_CLOSE, MARKET_OPEN, _is_trading_day


REASON_MARKET_OPEN = (
    "市場が開いているため取得を開始しませんでした"
    "（取引時間 9:00〜15:30）"
)
_OVERRUN_REASON_RE = re.compile(
    r"完了見込みが \d{4}年\d{1,2}月\d{1,2}日 の 9:00 を超えるため"
    r"取得を開始しませんでした"
)
_LEGACY_OVERRUN_REASON = (
    "完了見込みが翌取引日の 9:00 を超えるため"
    "取得を開始しませんでした"
)


def is_overrun_reason(reason):
    """reason が（廃止済みの）完了見込み超過の理由文言なら True。"""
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


def _fetch_refusal(now, holidays):
    """市場が開いている時間帯は取得を開始しない。"""
    if _is_trading_day(now.date(), holidays) \
            and MARKET_OPEN <= now.time() < MARKET_CLOSE:
        return REASON_MARKET_OPEN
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
    Decimal で厳密に > 0.30 を判定する。"""
    prev_close = fields.get("前日終値")
    if prev_close is not None and prev_close > 0:
        move = abs(Decimal(str(price)) / Decimal(str(prev_close)) - 1)
        if move > Decimal("0.30"):
            return "move vs previous close exceeds 30%"
    return None


def _price_plausibility_rejection(price, fields):
    """価格そのものの妥当性に関するガード条件（価格＝出来高・
    当日の高値安値の範囲外・前日終値比 ±30% 超）だけを判定し、
    理由を返す（妥当なら None）。"""
    return (
        _reject_price_equals_volume(price, fields)
        or _reject_price_outside_day_range(price, fields)
        or _reject_move_vs_prev_close_exact(price, fields)
    )
