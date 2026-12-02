"""夜間バッチと手動取得のパイプライン。

main.py から切り出した取得まわりの実装。fetch_all / _store_quote /
_finish_run / scheduler を置く。振る舞いは変えない（純粋な移動）。

db() と取得ロックは呼び出し側から注入する。手動取得 (/fetch) と
夜間バッチ (scheduler) が同じロックを共有するためで、ロックの
実体は main.py が持つ (_fetch_lock)。db も同じく main.py の
ものを使う。引数を省略した場合はこのモジュールの既定
(db.py の db) を使う。
"""

import asyncio
import logging
import random
import re
from datetime import date, datetime, time, timedelta

import httpx

from app.config import JST
from app.db import db as _default_db
from app.observability import emit_event
from app.settings import app_config
from app.yahoo import (
    UA,
    parse_index_page,
    parse_jp_page,
    parse_profile_page,
    suffix_for_market,
)

logger = logging.getLogger("stock-app")

HOLIDAY_CSV_URL = "https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv"
ESTIMATED_SECONDS_PER_CODE = 45
ESTIMATE_BUFFER = timedelta(hours=1)
MARKET_OPEN = time(9, 0)
MARKET_CLOSE = time(15, 30)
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


def _load_holidays(conn):
    return {
        r["holiday_date"]
        for r in conn.execute(
            "SELECT holiday_date FROM trading_holidays"
        ).fetchall()
    }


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


def _store_snapshot(conn, code, price, fields, snap_date):
    """Upsert one row of daily_snapshots from parsed page fields.

    Missing fields are stored (and, on a same-day refetch, overwritten)
    as NULL: the stock path has always replaced the whole row. The
    Nikkei path passes only the OHLC fields, so its other columns
    stay NULL. Sharing one UPDATE SET over all value columns relies
    on each code's row being written by exactly one path — for N225
    the extra columns are always NULL, so overwriting them with NULL
    changes nothing observable."""
    volume = fields.get("出来高")
    conn.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, open_price, day_high, day_low, volume,"
        " market_cap_m, dividend_forecast, dividend_yield, per, pbr)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        " ON CONFLICT (code, snap_date) DO UPDATE SET"
        " close_price=EXCLUDED.close_price,"
        " prev_close=EXCLUDED.prev_close,"
        " open_price=EXCLUDED.open_price, day_high=EXCLUDED.day_high,"
        " day_low=EXCLUDED.day_low, volume=EXCLUDED.volume,"
        " market_cap_m=EXCLUDED.market_cap_m,"
        " dividend_forecast=EXCLUDED.dividend_forecast,"
        " dividend_yield=EXCLUDED.dividend_yield, per=EXCLUDED.per,"
        " pbr=EXCLUDED.pbr",
        (
            code,
            snap_date,
            price,
            fields.get("前日終値"),
            fields.get("始値"),
            fields.get("高値"),
            fields.get("安値"),
            int(volume) if volume is not None else None,
            fields.get("時価総額"),
            fields.get("1株配当（会社予想）"),
            fields.get("配当利回り（会社予想）"),
            fields.get("PER（会社予想）"),
            fields.get("PBR（実績）"),
        ),
    )


def _store_quote(conn, code, price, fields, snap_date, run_id=None,
                 update_dividend=True, store_snapshot=True):
    """Save one fetched quote: the raw price point, the daily
    snapshot, and (for held stocks only) the dividend master
    auto-update with its change record. Candidates pass
    update_dividend=False so research stocks never enter the
    dividend/benefit master. The caller commits."""
    div = fields.get("1株配当（会社予想）")
    volume = fields.get("出来高")
    conn.execute(
        "INSERT INTO price_points(code, captured_at, price,"
        " day_high, day_low, volume)"
        " VALUES (%s, now(), %s, %s, %s, %s)",
        (
            code,
            price,
            fields.get("高値"),
            fields.get("安値"),
            int(volume) if volume is not None else None,
        ),
    )
    if store_snapshot:
        _store_snapshot(conn, code, price, fields, snap_date)
    if div is not None and update_dividend:
        old_row = conn.execute(
            "SELECT dividend_forecast FROM dividend_benefits"
            " WHERE code = %s",
            (code,),
        ).fetchone()
        if (
            old_row
            and old_row["dividend_forecast"] is not None
            and float(old_row["dividend_forecast"]) != float(div)
        ):
            conn.execute(
                "INSERT INTO dividend_changes(run_id, code,"
                " old_div, new_div) VALUES (%s, %s, %s, %s)",
                (run_id, code, old_row["dividend_forecast"], div),
            )
        conn.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto) VALUES (%s, %s, %s)"
            " ON CONFLICT (code) DO UPDATE SET"
            " dividend_auto=EXCLUDED.dividend_auto,"
            " dividend_forecast=EXCLUDED.dividend_forecast",
            (code, div, div),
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
    if volume is not None and price == volume:
        return "price equals volume"
    if (
        open_price is None
        and day_high is None
        and day_low is None
        and volume is None
    ):
        return "open/high/low/volume all missing"
    if (
        day_high is not None
        and day_low is not None
        and not day_low <= price <= day_high
    ):
        return "price outside the day range"
    if (
        prev_close is not None
        and prev_close > 0
        and abs(price / prev_close - 1) > 0.30
    ):
        return "move vs previous close exceeds 30%"
    return None


async def fetch_all(note="manual", *, db=_default_db, lock):
    """全銘柄を取得する。lock は必須: 手動取得と夜間バッチが同じ
    ロックを共有するため、呼び出し側 (main.py の _fetch_lock) を
    渡すこと。"""
    if lock.locked():
        return
    async with lock:
        now = datetime.now(JST)
        if note == "batch":
            await _refresh_holidays_if_needed(db, now)
        with db() as conn:
            # Targets: held stocks plus purchase candidates (candidates
            # are refreshed too, but never enter the dividend master).
            targets = conn.execute(
                "SELECT code, market FROM ("
                " SELECT DISTINCT h.code, s.market FROM holdings h"
                " JOIN stocks s ON s.code = h.code"
                " UNION"
                " SELECT c.code, s.market FROM candidates c"
                " JOIN stocks s ON s.code = c.code"
                ") ORDER BY code"
            ).fetchall()
            holding_codes = {
                r["code"]
                for r in conn.execute(
                    "SELECT DISTINCT code FROM holdings"
                ).fetchall()
            }
            # Industry changes rarely: fetch the profile page only
            # when the industry is unknown or ~6 months stale, so the
            # extra request does not double every night's batch.
            industry_due = {
                r["code"]
                for r in conn.execute(
                    "SELECT code FROM stocks WHERE industry IS NULL"
                    " OR industry_fetched_on IS NULL"
                    " OR industry_fetched_on < CURRENT_DATE - 180"
                ).fetchall()
            }
            holidays = _load_holidays(conn)
            refusal = _fetch_refusal(now, len(targets), holidays)
            snap_date = _snapshot_date(now, holidays)
            if refusal is not None:
                run_id = conn.execute(
                    "INSERT INTO fetch_runs(started_at, finished_at, note,"
                    " total_count, done_count, ok_count, ng_count)"
                    " VALUES (now(), now(), %s, 0, 0, 0, 0) RETURNING id",
                    (f"{note} / {refusal}",),
                ).fetchone()["id"]
                conn.commit()
                emit_event(
                    "fetch.refused", severity="WARNING", run_id=run_id,
                    kind=note, reason=refusal,
                )
                return
            run_id = conn.execute(
                "INSERT INTO fetch_runs(started_at, note, total_count, done_count)"
                " VALUES (now(), %s, %s, 0) RETURNING id",
                (note, len(targets)),
            ).fetchone()["id"]
            conn.commit()
        emit_event("fetch.started", run_id=run_id, kind=note, total=len(targets))
        ok = ng = 0
        first_error = None
        try:
            async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=25) as client:
                for t in targets:
                    code = t["code"]
                    # All quotes come from the Yahoo! Finance Japan quote pages
                    # (suffix per exchange: .T/.N/.S/.F). The pages also carry
                    # the company-forecast dividend, which auto-updates the
                    # master.
                    suffix = suffix_for_market(t["market"])
                    try:
                        r = await client.get(
                            f"https://finance.yahoo.co.jp/quote/{code}.{suffix}"
                        )
                        if r.status_code != 200:
                            raise RuntimeError(f"HTTP {r.status_code}")
                        price, fields = parse_jp_page(r.text)
                        if price is None or price <= 0:
                            raise RuntimeError("price not found in page")
                        rejection = _quote_rejection(price, fields)
                        if rejection is not None:
                            raise RuntimeError(
                                f"implausible quote rejected: {rejection}"
                            )
                        industry = None
                        if code in industry_due:
                            # A failed profile fetch must not fail the quote.
                            try:
                                pr = await client.get(
                                    f"https://finance.yahoo.co.jp/quote/{code}.{suffix}/profile"
                                )
                                if pr.status_code == 200:
                                    industry = parse_profile_page(pr.text)
                            except Exception:
                                industry = None
                            await asyncio.sleep(random.uniform(3, 8))
                        with db() as conn:
                            _store_quote(
                                conn, code, price, fields, snap_date,
                                run_id=run_id,
                                update_dividend=code in holding_codes,
                            )
                            if industry:
                                conn.execute(
                                    "UPDATE stocks SET industry = %s,"
                                    " industry_fetched_on = CURRENT_DATE"
                                    " WHERE code = %s",
                                    (industry, code),
                                )
                            conn.commit()
                        ok += 1
                    except Exception as e:
                        ng += 1
                        emit_event(
                            "fetch.code_failed",
                            severity="WARNING",
                            run_id=run_id,
                            code=code,
                            error=f"{type(e).__name__}: {e}"[:200],
                        )
                        if first_error is None:
                            first_error = f"{type(e).__name__}: {e}"[:120]
                    # A progress-update failure is not a per-code failure:
                    # log it and keep going, so a transient DB hiccup
                    # cannot stall the whole batch (same class of bug as
                    # the _finish_run one fixed for run 7).
                    try:
                        with db() as conn:
                            conn.execute(
                                "UPDATE fetch_runs SET done_count = done_count + 1 WHERE id = %s",
                                (run_id,),
                            )
                            conn.commit()
                    except Exception:
                        logger.exception(
                            "fetch run %s: progress update failed for %s",
                            run_id,
                            code,
                        )
                    # Gentle pacing: Yahoo rate-limits bursts from this network.
                    # 25-45s with random jitter per request (verified 2026-11-25).
                    await asyncio.sleep(random.uniform(25, 45))
            # Nikkei 225 close, from the same source (Yahoo! Finance Japan,
            # quote/998407.O). Stored as a daily snapshot only (code N225);
            # a failure here must not affect the stock counts above.
            try:
                async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=25) as ic:
                    r = await ic.get("https://finance.yahoo.co.jp/quote/998407.O")
                    if r.status_code != 200:
                        raise RuntimeError(f"HTTP {r.status_code}")
                    nprice, nfields = parse_index_page(r.text)
                    if nprice is None or nprice <= 0:
                        raise RuntimeError("index price not found in page")
                    with db() as conn:
                        # Only the OHLC fields are passed: the parsed
                        # page fields can carry more (e.g. volume), but
                        # an index snapshot keeps the rest NULL.
                        _store_snapshot(
                            conn,
                            "N225",
                            nprice,
                            {
                                key: nfields.get(key)
                                for key in ("前日終値", "始値", "高値", "安値")
                            },
                            snap_date,
                        )
                        conn.commit()
            except Exception:
                logger.exception("Nikkei 225 fetch failed (run %s)", run_id)
        finally:
            await _finish_run(run_id, ok, ng, first_error, db=db)
        emit_event("fetch.finished", run_id=run_id, kind=note, ok=ok, ng=ng)


async def _finish_run(run_id, ok, ng, first_error, *, db=_default_db):
    """Record a fetch run's completion. This used to be a single unguarded
    UPDATE at the very end of fetch_all: if it failed, the scheduler's
    blanket `except: pass` swallowed the error and the run stayed
    'running' forever (run 7, 2026-11-26). Retry a few times and log
    every failure so it cannot go unnoticed again."""
    for attempt in range(1, 4):
        try:
            with db() as conn:
                conn.execute(
                    "UPDATE fetch_runs SET finished_at=now(), ok_count=%s, ng_count=%s,"
                    " note = CASE WHEN %s::text IS NULL THEN note"
                    " ELSE note || ' / ' || %s::text END"
                    " WHERE id=%s",
                    (ok, ng, first_error, first_error, run_id),
                )
                conn.commit()
            return
        except Exception:
            logger.exception(
                "fetch run %s: completion update failed (attempt %s/3)",
                run_id,
                attempt,
            )
            await asyncio.sleep(2)
    logger.error("fetch run %s: completion update gave up after 3 attempts", run_id)


def next_run_at(now, start_time):
    """start_time ("HH:MM") の次回発生時刻を返す。今日のその時刻
    （秒・マイクロ秒は0）が now より後なら今日、そうでなければ翌日。"""
    hour, minute = (int(part) for part in start_time.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


async def scheduler(*, db=_default_db, lock):
    """設定された開始時刻 (fetch_start_time、デフォルト01:00 JST) に
    fetch_all("batch") を実行する。lock は必須 (fetch_all の docstring
    を参照)。待機中は最大60秒ごとに設定を読み直して次回を再計算する
    ので、開始時刻の変更は再起動なしで反映される。設定時刻を過ぎた
    時刻への変更では即時実行せず、次回発生時刻に実行する。"""
    while True:
        try:
            with db() as conn:
                start_time = app_config(conn)["fetch_start_time"]
            now = datetime.now(JST)
            target = next_run_at(now, start_time)
            wait_seconds = min((target - now).total_seconds(), 60)
            await asyncio.sleep(wait_seconds)
            if datetime.now(JST) < target:
                continue
            try:
                await fetch_all("batch", db=db, lock=lock)
            except Exception:
                logger.exception("scheduled fetch failed")
        except Exception:
            # 設定の読み直しは最大60秒ごとに行うため、一時的なDB障害で
            # 例外がループを抜けるとスケジューラが恒常停止してしまう。
            # 記録してバックオフを挟み、次の反復で回復を待つ。
            logger.exception(
                "scheduler iteration failed; retrying in 60 seconds"
            )
            await asyncio.sleep(60)
