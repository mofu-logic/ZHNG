"""夜間バッチと手動取得のパイプライン（取得本体と入口）。

関心事ごとの実体は分割先モジュールに置く（Issue #441）。
- 実行状態: fetch_state.py
- 拒否判定・価格の妥当性チェック: fetch_guard.py
- 保存・対象選定・run の記録: fetch_store.py
- スケジューラ: fetch_scheduler.py
- 取引日判定・祝日カレンダー: trading_calendar.py（#199）

このモジュールは取得本体（fetch_all と銘柄・日経の取得）と、
分割先の名前の再エクスポートを持つ。従来の app.fetch_service
経由の import（routes/master の _store_quote 等、テストの
next_run_at 等）はそのまま使える。テストが差し替える境界
（fetch_all / datetime / _fetch_and_store_one）はここに置き、
スケジューラへは呼び出し時点でこのモジュールの名前を渡す。

db() と取得ロックは呼び出し側から注入する。手動取得 (/fetch) と
夜間バッチ (scheduler) が同じロックを共有するためで、ロックの
実体は main.py が持つ (_fetch_lock)。db も同じく main.py の
ものを使う。引数を省略した場合はこのモジュールの既定
(db.py の db) を使う。
"""

import asyncio
import logging
import random
from datetime import datetime

import httpx

from app.config import JST
from app.db import db as _default_db
from app.fetch_guard import (
    REASON_MARKET_OPEN as REASON_MARKET_OPEN,
    _fetch_refusal,
    _price_plausibility_rejection as _price_plausibility_rejection,
    _quote_rejection,
    is_overrun_reason as is_overrun_reason,
    refusal_reason_from_note as refusal_reason_from_note,
)
from app.fetch_scheduler import next_run_at as next_run_at
from app.fetch_scheduler import scheduler as _scheduler_impl
from app.fetch_state import (
    _set_fetch_running,
    _set_retry_scheduled as _set_retry_scheduled,
    fetch_in_progress as fetch_in_progress,
)
from app.fetch_store import (
    _finish_run as _finish_run,
    _load_fetch_targets,
    _load_holding_codes,
    _load_industry_due_codes,
    _record_fetch_progress,
    _record_refused_run,
    _start_fetch_run,
    _store_quote as _store_quote,
    _store_snapshot,
)
from app.observability import emit_event
from app.yahoo import (
    UA,
    parse_index_page,
    parse_jp_page,
    parse_profile_page,
    parse_stock_name,
    suffix_for_market,
)
from app.trading_calendar import (
    _load_holidays,
    _refresh_holidays_if_needed,
    _snapshot_date,
)

logger = logging.getLogger("stock-app")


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


async def scheduler(*, db=_default_db, lock):
    """夜間バッチのスケジューラ。実体は fetch_scheduler 側。

    fetch_all と現在時刻は呼び出し時点でこのモジュールの名前を
    渡す（テストが差し替える接点を従来どおり効かせるため）。"""
    return await _scheduler_impl(
        db=db,
        lock=lock,
        fetch_all=fetch_all,
        now_fn=lambda: datetime.now(JST),
    )
