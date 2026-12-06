"""夜間バッチと手動取得のパイプライン。

main.py から切り出した取得まわりの実装。fetch_all / _store_quote /
_finish_run / scheduler を置く。振る舞いは変えない（純粋な移動）。
取引日判定・祝日カレンダーの読み込みと年次更新・スナップショット日の
帰属は app.trading_calendar へ切り出した（Issue #199）。依存は
fetch_service → trading_calendar の一方向で、trading_calendar は
このモジュールを import しない。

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
from datetime import datetime, timedelta
from decimal import Decimal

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
    parse_stock_name,
    suffix_for_market,
)
from app.trading_calendar import (
    MARKET_CLOSE,
    MARKET_OPEN,
    _is_trading_day,
    _load_holidays,
    _next_trading_day,
    _refresh_holidays_if_needed,
    _snapshot_date,
)

logger = logging.getLogger("stock-app")


# ---------------------------------------------------------------------------
# 取得状態（Issue #236）
#
# 「データ取得中」は、取得の実行中に加えて再試行の待機中（再試行が
# 予定されている間）も含む。状態はこのモジュールに置き、fetch_all と
# scheduler が更新し、設定画面と設定 API は fetch_in_progress() で読む。
_fetch_running = False
_retry_scheduled_at = None


def fetch_in_progress():
    """取得の実行中、または再試行の待機中なら True。"""
    return _fetch_running or _retry_scheduled_at is not None


def _set_fetch_running(value):
    global _fetch_running
    _fetch_running = bool(value)


def _set_retry_scheduled(at):
    global _retry_scheduled_at
    _retry_scheduled_at = at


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
        " market_cap_m, dividend_forecast, dividend_yield, per, pbr,"
        " equity_ratio)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        " ON CONFLICT (code, snap_date) DO UPDATE SET"
        " close_price=EXCLUDED.close_price,"
        " prev_close=EXCLUDED.prev_close,"
        " open_price=EXCLUDED.open_price, day_high=EXCLUDED.day_high,"
        " day_low=EXCLUDED.day_low, volume=EXCLUDED.volume,"
        " market_cap_m=EXCLUDED.market_cap_m,"
        " dividend_forecast=EXCLUDED.dividend_forecast,"
        " dividend_yield=EXCLUDED.dividend_yield, per=EXCLUDED.per,"
        " pbr=EXCLUDED.pbr, equity_ratio=EXCLUDED.equity_ratio",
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
            fields.get("自己資本比率（実績）"),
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
    # 候補の配当変化の参照元は直前の日次スナップショット (#114)。
    # スナップショットを上書きする前に前回値を控える。当日分が
    # 既にある場合はそれが直前値になる（同日2回目の取得でも
    # 保有銘柄の現在値比較と同じ意味になるよう、当日行も含める）。
    prev_snap_div = None
    if store_snapshot and snap_date is not None:
        prev_row = conn.execute(
            "SELECT dividend_forecast FROM daily_snapshots"
            " WHERE code = %s AND snap_date <= %s"
            " ORDER BY snap_date DESC LIMIT 1",
            (code, snap_date),
        ).fetchone()
        if prev_row is not None:
            prev_snap_div = prev_row["dividend_forecast"]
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
    elif div is not None and store_snapshot:
        # 購入候補はマスタに乗せない代わりに、前回スナップショットと
        # 比較して配当変化を記録する (#114)。前回値が無い初回取得
        # では記録しない。
        if (
            prev_snap_div is not None
            and float(prev_snap_div) != float(div)
        ):
            conn.execute(
                "INSERT INTO dividend_changes(run_id, code,"
                " old_div, new_div) VALUES (%s, %s, %s, %s)",
                (run_id, code, prev_snap_div, div),
            )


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


def _load_fetch_targets(conn):
    """取得対象（保有銘柄＋購入候補）をコード順に返す。候補も
    価格は更新するが、配当マスタには入れない（呼び出し側で判定）。"""
    return conn.execute(
        "SELECT code, market FROM ("
        " SELECT DISTINCT h.code, s.market FROM holdings h"
        " JOIN stocks s ON s.code = h.code"
        " UNION"
        " SELECT c.code, s.market FROM candidates c"
        " JOIN stocks s ON s.code = c.code"
        ") ORDER BY code"
    ).fetchall()


def _load_holding_codes(conn):
    """保有銘柄コードの集合（配当マスタ自動更新の対象判定用）。"""
    return {
        r["code"]
        for r in conn.execute(
            "SELECT DISTINCT code FROM holdings"
        ).fetchall()
    }


def _load_industry_due_codes(conn):
    """業種の取得が要る銘柄コードの集合。業種はめったに変わらない
    ため、未取得か約6か月古い場合だけプロフィールページも取る。"""
    return {
        r["code"]
        for r in conn.execute(
            "SELECT code FROM stocks WHERE industry IS NULL"
            " OR industry_fetched_on IS NULL"
            " OR industry_fetched_on < CURRENT_DATE - 180"
        ).fetchall()
    }


def _record_refused_run(conn, note, refusal):
    """取得を開始しない run を理由つきで記録し、run_id を返す。"""
    run_id = conn.execute(
        "INSERT INTO fetch_runs(started_at, finished_at, note,"
        " total_count, done_count, ok_count, ng_count)"
        " VALUES (now(), now(), %s, 0, 0, 0, 0) RETURNING id",
        (f"{note} / {refusal}",),
    ).fetchone()["id"]
    conn.commit()
    return run_id


def _start_fetch_run(conn, note, total):
    """取得を開始する run を記録し、run_id を返す。"""
    run_id = conn.execute(
        "INSERT INTO fetch_runs(started_at, note, total_count, done_count)"
        " VALUES (now(), %s, %s, 0) RETURNING id",
        (note, total),
    ).fetchone()["id"]
    conn.commit()
    return run_id


async def _fetch_industry(client, code, suffix):
    """プロフィールページから業種を取る。失敗しても株価取得は
    失敗させないため、取れなければ None を返す。"""
    industry = None
    try:
        pr = await client.get(
            f"https://finance.yahoo.co.jp/quote/{code}.{suffix}/profile"
        )
        if pr.status_code == 200:
            industry = parse_profile_page(pr.text)
    except Exception:
        industry = None
    await asyncio.sleep(random.uniform(3, 8))
    return industry


async def _fetch_and_store_one(client, target, *, db, snap_date,
                               run_id, holding_codes, industry_due):
    """1銘柄の株価ページを取得し、検証して保存する。失敗時は
    例外を送出し、呼び出し側が銘柄単位の失敗として数える。"""
    code = target["code"]
    # All quotes come from the Yahoo! Finance Japan quote pages
    # (suffix per exchange: .T/.N/.S/.F). The pages also carry
    # the company-forecast dividend, which auto-updates the
    # master.
    suffix = suffix_for_market(target["market"])
    r = await client.get(
        f"https://finance.yahoo.co.jp/quote/{code}.{suffix}"
    )
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    price, fields = parse_jp_page(r.text)
    stock_name = parse_stock_name(r.text, code)
    if price is None or price <= 0:
        raise RuntimeError("price not found in page")
    rejection = _quote_rejection(price, fields)
    if rejection is not None:
        raise RuntimeError(
            f"implausible quote rejected: {rejection}"
        )
    industry = None
    if code in industry_due:
        industry = await _fetch_industry(client, code, suffix)
    with db() as conn:
        _store_quote(
            conn, code, price, fields, snap_date,
            run_id=run_id,
            update_dividend=code in holding_codes,
        )
        if stock_name:
            conn.execute(
                "UPDATE stocks SET name = %s"
                " WHERE code = %s AND name <> %s",
                (stock_name, code, stock_name),
            )
        if industry:
            conn.execute(
                "UPDATE stocks SET industry = %s,"
                " industry_fetched_on = CURRENT_DATE"
                " WHERE code = %s",
                (industry, code),
            )
        conn.commit()


def _record_fetch_progress(db, run_id, code):
    """run の進捗（done_count）を1件進める。進捗更新の失敗は
    銘柄単位の失敗ではないため、記録して続行する（一時的な DB の
    hiccup でバッチ全体が止まらないようにする。_finish_run の
    run 7 の不具合と同じ種類の対策）。"""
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


async def _fetch_nikkei(db, snap_date, run_id):
    """日経平均の終値を日次スナップショット（code N225）だけに
    保存する。失敗しても銘柄側の件数には影響させない。"""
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


async def fetch_all(note="manual", *, db=_default_db, lock):
    """全銘柄を取得する。lock は必須: 手動取得と夜間バッチが同じ
    ロックを共有するため、呼び出し側 (main.py の _fetch_lock) を
    渡すこと。"""
    if lock.locked():
        return
    async with lock:
        _set_fetch_running(True)
        try:
            now = datetime.now(JST)
            if note == "batch":
                await _refresh_holidays_if_needed(db, now)
            with db() as conn:
                targets = _load_fetch_targets(conn)
                holding_codes = _load_holding_codes(conn)
                industry_due = _load_industry_due_codes(conn)
                holidays = _load_holidays(conn)
                refusal = _fetch_refusal(now, len(targets), holidays)
                snap_date = _snapshot_date(now, holidays)
                if refusal is not None:
                    run_id = _record_refused_run(conn, note, refusal)
                    emit_event(
                        "fetch.refused", severity="WARNING", run_id=run_id,
                        kind=note, reason=refusal,
                    )
                    return
                run_id = _start_fetch_run(conn, note, len(targets))
            emit_event("fetch.started", run_id=run_id, kind=note, total=len(targets))
            ok = ng = 0
            first_error = None
            try:
                async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=25) as client:
                    for t in targets:
                        code = t["code"]
                        try:
                            await _fetch_and_store_one(
                                client, t, db=db, snap_date=snap_date,
                                run_id=run_id, holding_codes=holding_codes,
                                industry_due=industry_due,
                            )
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
                        _record_fetch_progress(db, run_id, code)
                        # Gentle pacing: Yahoo rate-limits bursts from this network.
                        # 25-45s with random jitter per request (verified 2026-11-25).
                        await asyncio.sleep(random.uniform(25, 45))
                # Nikkei 225 close, from the same source (Yahoo! Finance Japan,
                # quote/998407.O). Stored as a daily snapshot only (code N225);
                # a failure here must not affect the stock counts above.
                await _fetch_nikkei(db, snap_date, run_id)
            finally:
                await _finish_run(run_id, ok, ng, first_error, db=db)
            emit_event("fetch.finished", run_id=run_id, kind=note, ok=ok, ng=ng)
        finally:
            _set_fetch_running(False)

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
    時刻への変更では即時実行せず、次回発生時刻に実行する。
    fetch_all("batch") が例外で落ちた場合は30分後に1回だけ
    fetch_all("batch-retry") で再試行する。再試行予定時刻も通常の
    次回開始時刻と並ぶ「次の予定」として同じループで扱い、待機中の
    60秒ごとの設定読み直しは止めない。再試行が例外で落ちても
    それ以上は再試行せず、例外はログに残す。"""
    retry_at = None
    while True:
        try:
            with db() as conn:
                start_time = app_config(conn)["fetch_start_time"]
            now = datetime.now(JST)
            target = next_run_at(now, start_time)
            is_retry = retry_at is not None and retry_at <= target
            if is_retry:
                target = retry_at
            wait_seconds = min(
                max((target - now).total_seconds(), 0), 60
            )
            await asyncio.sleep(wait_seconds)
            if datetime.now(JST) < target:
                continue
            note = "batch-retry" if is_retry else "batch"
            failure_message = (
                "scheduled fetch retry failed"
                if is_retry
                else "scheduled fetch failed"
            )
            if is_retry:
                retry_at = None
                _set_retry_scheduled(None)
            try:
                await fetch_all(note, db=db, lock=lock)
            except Exception:
                logger.exception(failure_message)
                if not is_retry:
                    retry_at = datetime.now(JST) + timedelta(minutes=30)
                    _set_retry_scheduled(retry_at)
        except Exception:
            # 設定の読み直しは最大60秒ごとに行うため、一時的なDB障害で
            # 例外がループを抜けるとスケジューラが恒常停止してしまう。
            # 記録してバックオフを挟み、次の反復で回復を待つ。
            logger.exception(
                "scheduler iteration failed; retrying in 60 seconds"
            )
            await asyncio.sleep(60)
