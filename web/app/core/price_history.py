"""銘柄詳細「株価推移」のデータ組み立て（Issue #74）。

終値と出来高は2つの蓄積を日付で接続する。

- 株式相場表由来の日次スナップショット（daily_snapshots、本体DB）。
  現在値の正であり、重なる日はこちらを優先する。
- 蓄積した日足（jquants_daily_bars、解析用DB）。相場表分が無い
  過去日を補う。解析用DBが読めない場合は相場表分だけで出す。

分割・併合の調整係数は効力発生日に付く係数であり（実データで
確認：係数が1でない行は銘柄ごとに効力発生日だけに現れ、その日の
終値は既に分割後の水準）、それより前の終値へ係数の累積を掛けると
分割後の水準へ換算できる。出来高は逆に係数の累積で割る。平均
取得単価の過去値も同じ換算をして、終値と比較できる水準にそろえる。
調整係数がまだ蓄積に届いていない直近の分割・併合は換算できず、
その前後で段差が残る（係数が届けば自動でそろう）。

出来高0で前日終値を引き継いだ相場表行は、約定のない日の参考値
であり終値として扱わない（蓄積日足では同じ日が終値なしになる）。
終値が無い日と、10日を超える空白（取り込みの欠け等）では線を切る。

期間の絞り込みと期間統計はサーバ側で計算する（ADR 008）。期間の
起点はその銘柄の直近の終値日から数える（データが古い銘柄でも
直近の期間が見えるようにするため）。
"""
import calendar
import logging
from datetime import date

from app.analysis_db import analysis_db_conn
from app.config import INDUSTRY_PALETTE
from app.core.derivation_trace import derive_trace
from app.edinet_documents import normalize_stock_code
from app.services import list_holding_events

logger = logging.getLogger("stock-app")

# 期間タブ（ろじさん合意：2年の次は5年刻みで全期間まで）。
# データが無い期間でもタブは出す（将来データが伸びる前提）。
PERIODS = (
    ("1m", "1か月", 1),
    ("3m", "3か月", 3),
    ("6m", "6か月", 6),
    ("1y", "1年", 12),
    ("2y", "2年", 24),
    ("5y", "5年", 60),
    ("10y", "10年", 120),
    ("15y", "15年", 180),
    ("20y", "20年", 240),
    ("all", "全期間", None),
)
DEFAULT_PERIOD = "1y"
_PERIOD_MONTHS = {key: months for key, _label, months in PERIODS}

# これを超える日付の空白では線を切る。週末と祝日が続く最長でも
# 10日程度であり、それを超える空白は欠損として扱う。
_GAP_BREAK_DAYS = 10


def period_start(latest, period):
    """期間の開始日。latest は直近の終値日、全期間は None。"""
    months = _PERIOD_MONTHS[period]
    if months is None:
        return None
    index = latest.year * 12 + (latest.month - 1) - months
    year, month = index // 12, index % 12 + 1
    day = min(latest.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _num(value):
    return None if value is None else float(value)


def _merged_points(snapshot_rows, bar_rows):
    """日付ごとの (終値, 出来高)。相場表分を優先し、日足で補う。"""
    points = {}
    for row in bar_rows:
        points[row["bar_date"]] = (_num(row["close"]),
                                   _num(row["volume"]))
    for row in snapshot_rows:
        close = _num(row["close_price"])
        volume = _num(row["volume"])
        if volume == 0:
            # 約定のない日の引き継ぎ終値は終値として扱わない
            close = None
        existing = points.get(row["snap_date"])
        if close is None and existing is not None \
                and existing[0] is not None:
            continue
        points[row["snap_date"]] = (
            close,
            volume if volume is not None
            else (existing[1] if existing else None))
    return points


def _factor_events(bar_rows):
    """効力発生日ごとの調整係数（1でないものだけ）。"""
    return sorted(
        (row["bar_date"], float(row["adj_factor"]))
        for row in bar_rows
        if row.get("adj_factor") is not None
        and float(row["adj_factor"]) != 1.0)


def _cumulative_factor(events, day):
    """day より後の調整係数の累積（分割後の水準への換算係数）。"""
    factor = 1.0
    for event_day, event_factor in events:
        if event_day > day:
            factor *= event_factor
    return factor


def _avg_at(steps, day, factor):
    """day 時点の平均取得単価（分割後の水準へ換算済み）。"""
    value = None
    for step_day, step_value in steps:
        if step_day > day:
            break
        value = step_value
    if value is None:
        return None
    return value * factor


def _stats(days, closes):
    pairs = [(d, c) for d, c in zip(days, closes) if c is not None]
    if not pairs:
        return {"from": None, "to": None, "high": None, "low": None,
                "change_pct": None}
    first_day, first = pairs[0]
    last_day, last = pairs[-1]
    return {
        "from": first_day.isoformat(),
        "to": last_day.isoformat(),
        "high": max(c for _d, c in pairs),
        "low": min(c for _d, c in pairs),
        "change_pct": (last / first - 1) * 100 if first else None,
    }


def build_price_history(snapshot_rows, bar_rows, avg_steps,
                        target_price, period):
    """接続・換算・期間絞り込み済みのグラフ系列を返す純粋関数。

    avg_steps は (発生日, 平均取得単価 or None) の昇順リストで、
    その日から次の変化までその単価が続く。target_price は保有が
    無い購入候補の希望購入価格（保有時は None を渡す）。
    """
    points = _merged_points(snapshot_rows, bar_rows)
    events = _factor_events(bar_rows)
    steps = sorted(avg_steps)
    close_days = [d for d in sorted(points) if points[d][0] is not None]
    if not close_days:
        return {
            "period": period, "dates": [], "closes": [], "volumes": [],
            "avg_prices": [], "target_price": None,
            "line_kind": None,
            "stats": _stats([], []),
            "palette": list(INDUSTRY_PALETTE),
        }
    start = period_start(close_days[-1], period)
    in_period = [d for d in close_days
                 if start is None or d >= start]
    days = [d for d in sorted(points)
            if in_period[0] <= d <= in_period[-1]]
    dates, closes, volumes, avg_prices = [], [], [], []
    adjusted = []
    previous = None
    for day in days:
        if previous is not None \
                and (day - previous).days > _GAP_BREAK_DAYS:
            dates.append("")
            closes.append(None)
            volumes.append(None)
            avg_prices.append(None)
        previous = day
        close, volume = points[day]
        factor = _cumulative_factor(events, day)
        dates.append(day.isoformat())
        adjusted_close = close * factor if close is not None else None
        closes.append(adjusted_close)
        adjusted.append(adjusted_close)
        volumes.append(
            volume / factor if volume is not None and factor else volume)
        avg_prices.append(_avg_at(steps, day, factor))
    line_kind = None
    if any(v is not None for v in avg_prices):
        line_kind = "avg"
    elif target_price is not None:
        line_kind = "target"
    return {
        "period": period,
        "dates": dates,
        "closes": closes,
        "volumes": volumes,
        "avg_prices": avg_prices,
        "target_price": target_price if line_kind == "target" else None,
        "line_kind": line_kind,
        "stats": _stats(days, adjusted),
        "palette": list(INDUSTRY_PALETTE),
    }


def _snapshot_rows(conn, code):
    return [dict(row) for row in conn.execute(
        "SELECT snap_date, close_price, volume FROM daily_snapshots"
        " WHERE code = %s ORDER BY snap_date", (code,)).fetchall()]


def _bar_rows(code):
    """蓄積日足。読めない場合は空（相場表分だけで出す）。"""
    try:
        with analysis_db_conn() as conn:
            exists = conn.execute(
                "SELECT to_regclass(%s) AS reg",
                ("public.jquants_daily_bars",)).fetchone()
            if not exists or exists["reg"] is None:
                return []
            return [dict(row) for row in conn.execute(
                "SELECT bar_date, close, volume, adj_factor"
                " FROM jquants_daily_bars WHERE stock_code = %s"
                " ORDER BY bar_date",
                (normalize_stock_code(code),)).fetchall()]
    except Exception as e:
        logger.warning(
            "price history bars load failed: %s", type(e).__name__)
        return []


def _avg_steps(conn, code):
    """保有イベントの導出から平均取得単価の変化時点を集める。

    キー（口座区分×証券会社）ごとの適用後状態を発生日順に合成し、
    合計株数で加重した平均取得単価が変わる日を段として返す。
    保有が無くなった日は None（線を切る）。
    """
    keys = conn.execute(
        "SELECT DISTINCT account_type, broker FROM holding_events"
        " WHERE code = %s ORDER BY account_type, broker",
        (code,)).fetchall()
    changes = []
    for key in keys:
        events = [dict(row) for row in list_holding_events(
            conn, code, key["account_type"], key["broker"])]
        # 訂正で発生日が置き換わったイベントは、訂正後の日を
        # 平均取得単価が切り替わる時点とする
        corrected_days = {}
        for event in events:
            if event.get("kind") in ("correction",
                                     "baseline_correction") \
                    and event.get("voided_at") is None \
                    and event.get("event_date") is not None:
                corrected_days[event.get("corrects_event_id")] = \
                    event["event_date"]
        for row in derive_trace(events):
            state = row["state"]
            day = corrected_days.get(
                row["event"].get("id"),
                row["event"].get("event_date"))
            if state is None or day is None:
                continue
            changes.append(
                (day, (key["account_type"], key["broker"]), state))
    changes.sort(key=lambda item: item[0])
    steps = []
    current = {}
    index = 0
    while index < len(changes):
        day = changes[index][0]
        while index < len(changes) and changes[index][0] == day:
            _day, key, state = changes[index]
            current[key] = state
            index += 1
        shares = sum(state[0] for state in current.values())
        if shares > 0 and all(
                state[1] is not None or state[0] == 0
                for state in current.values()):
            cost = sum(
                float(state[1]) * state[0]
                for state in current.values()
                if state[1] is not None)
            steps.append((day, cost / shares))
        else:
            steps.append((day, None))
    return steps


def load_price_history(conn, code, period=DEFAULT_PERIOD):
    """銘柄の株価推移系列を返す。保有時は平均取得単価の線、保有が
    無く購入候補で希望購入価格があるときはその線を出す。"""
    holdings = conn.execute(
        "SELECT 1 FROM holdings WHERE code = %s LIMIT 1",
        (code,)).fetchone()
    target_price = None
    avg_steps = []
    if holdings:
        avg_steps = _avg_steps(conn, code)
    else:
        row = conn.execute(
            "SELECT j.target_price FROM candidates c"
            " JOIN stock_judgments j ON j.code = c.code"
            " WHERE c.code = %s", (code,)).fetchone()
        if row is not None:
            target_price = _num(row["target_price"])
    return build_price_history(
        _snapshot_rows(conn, code), _bar_rows(code),
        avg_steps, target_price, period)
