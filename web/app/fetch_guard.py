"""価格の妥当性チェック。

fetch_service.py から切り出した（Issue #441）。候補登録で使う
価格があり得ない値なら保存前に拒否する。判定だけを持ち、
保存や取得そのものは行わない。

市場が開いている時間帯の開始拒否と完了見込み超過の拒否は
廃止したため、過去の run に記録された拒否理由を読む判定も
あわせて削除した。過去の拒否 run は取得履歴の行として残るが、
理由文の特別表示はしない。
"""
from decimal import Decimal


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
