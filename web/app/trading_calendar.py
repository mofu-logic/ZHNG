"""取引日カレンダーのサービス層。

fetch_service.py から取引日判定・祝日カレンダーの読み込みと
年次更新・スナップショット日の帰属を切り出したモジュール
（Issue #199）。振る舞いは変えない（純粋な移動）。

依存は一方向とする：このモジュールは fetch_service を
import せず、取得の実行・保存・スケジューラを持つ
fetch_service がこのモジュールを import する。
取引時間（MARKET_OPEN／MARKET_CLOSE）は取引日と
スナップショット日の帰属を決める正としてここに置き、
fetch_service の取得可否判定もここから import する。
"""

import logging
import re
from datetime import date, time, timedelta

import httpx

from app.db import db as _default_db
from app.observability import emit_event
from app.yahoo import UA

logger = logging.getLogger("stock-app")

HOLIDAY_CSV_URL = "https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv"
MARKET_OPEN = time(9, 0)
MARKET_CLOSE = time(15, 30)


def _is_fixed_closure(d):
    return (d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3)


def _is_trading_day(d, holidays):
    if d.weekday() >= 5 or _is_fixed_closure(d):
        return False
    return d not in holidays


def _shift_trading_day(d, holidays, step):
    cur = d + timedelta(days=step)
    while not _is_trading_day(cur, holidays):
        cur += timedelta(days=step)
    return cur


def _previous_trading_day(d, holidays):
    return _shift_trading_day(d, holidays, -1)


def _next_trading_day(d, holidays):
    return _shift_trading_day(d, holidays, 1)


def _snapshot_date(now, holidays):
    d = now.date()
    if _is_trading_day(d, holidays) and now.time() >= MARKET_CLOSE:
        return d
    return _previous_trading_day(d, holidays)


def _load_holidays(conn):
    return {
        r["holiday_date"]
        for r in conn.execute(
            "SELECT holiday_date FROM trading_holidays"
        ).fetchall()
    }


def is_trading_day(conn, d):
    return _is_trading_day(d, _load_holidays(conn))


def _calendar_state(conn):
    conn.execute(
        "INSERT INTO trading_calendar_state(id) VALUES (1)"
        " ON CONFLICT(id) DO NOTHING"
    )
    return conn.execute(
        "SELECT * FROM trading_calendar_state WHERE id = 1"
    ).fetchone()


def _parse_holiday_csv(text):
    rows = []
    for line in text.splitlines():
        parts = line.split(",")
        if len(parts) < 2:
            continue
        m = re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})", parts[0].strip())
        if not m:
            continue
        rows.append(
            (date(int(m.group(1)), int(m.group(2)), int(m.group(3))),
             parts[1].strip())
        )
    return rows


async def _refresh_holidays_if_needed(db, now):
    with db() as conn:
        state = _calendar_state(conn)
        conn.commit()
        last = state["last_success_date"]
        if (
            last is not None
            and (now.date() - last).days < 365
            and _load_holidays(conn)
        ):
            return
    rows = None
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": UA}, timeout=25
        ) as client:
            r = await client.get(HOLIDAY_CSV_URL)
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            content = getattr(r, "content", None)
            if content:
                try:
                    text = content.decode("shift_jis")
                except (UnicodeDecodeError, LookupError):
                    text = r.text
            else:
                text = r.text
            rows = _parse_holiday_csv(text)
            if not rows:
                raise RuntimeError("no holiday rows in CSV")
    except Exception:
        logger.exception("holiday CSV fetch failed")
        rows = None
    with db() as conn:
        _calendar_state(conn)
        if rows is None:
            conn.execute(
                "UPDATE trading_calendar_state"
                " SET refresh_failed = TRUE WHERE id = 1"
            )
        else:
            conn.execute("DELETE FROM trading_holidays")
            for holiday_date, name in rows:
                conn.execute(
                    "INSERT INTO trading_holidays(holiday_date, name)"
                    " VALUES (%s, %s) ON CONFLICT(holiday_date) DO NOTHING",
                    (holiday_date, name),
                )
            conn.execute(
                "UPDATE trading_calendar_state"
                " SET last_success_date = %s, refresh_failed = FALSE"
                " WHERE id = 1",
                (now.date(),),
            )
        conn.commit()
    if rows is None:
        emit_event(
            "fetch.holiday_failed", severity="WARNING",
            error="holiday CSV fetch failed",
        )


def holiday_refresh_failed(db=_default_db):
    with db() as conn:
        state = _calendar_state(conn)
        conn.commit()
        return bool(state["refresh_failed"])
