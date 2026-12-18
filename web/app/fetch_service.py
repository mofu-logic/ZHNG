"""夜間バッチと手動取得のパイプライン（取得本体と入口、#502）。

銘柄ごとのYahoo取得は廃止し、実行内容は次の2つに組み替えた。
- J-Quants蓄積分（銘柄名・市場・業種・配当予想）の本体DBへの
  反映（jquants_apply.py）。株価は株式相場表取り込みが正。
- 日経平均の終値取得（Yahoo!ファイナンス日本、残存する依存）。

関心事ごとの実体は分割先モジュールに置く（Issue #441）。
- 実行状態: fetch_state.py
- 拒否判定・価格の妥当性チェック: fetch_guard.py
- 保存・対象選定・run の記録: fetch_store.py
- スケジューラ: fetch_scheduler.py
- 取引日判定・祝日カレンダー: trading_calendar.py（#199）

db() と取得ロックは呼び出し側から注入する。手動取得 (/fetch) と
夜間バッチ (scheduler) が同じロックを共有するためで、ロックの
実体は main.py が持つ (_fetch_lock)。
"""

import logging
from datetime import datetime

import httpx

from app.analysis_db import analysis_db_conn, analysis_db_factory
from app.config import JST
from app.db import db as _default_db
from app.fetch_guard import (
    REASON_MARKET_OPEN as REASON_MARKET_OPEN,
    _fetch_refusal,
    _price_plausibility_rejection as _price_plausibility_rejection,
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
    _record_fetch_progress,
    _record_refused_run,
    _start_fetch_run,
    _store_quote as _store_quote,
    _store_snapshot,
    _update_latest_snapshot_indicators as _update_latest_snapshot_indicators,
)
from app.jquants_apply import apply_jquants_updates
from app.observability import emit_event
from app.trading_calendar import (
    _load_holidays,
    _refresh_holidays_if_needed,
    _snapshot_date,
)
from app.yahoo import UA, parse_index_page

logger = logging.getLogger("stock-app")


def _analysis_db_factory():
    """解析用DB接続ファクトリ（テストが差し替える接点）。"""
    return analysis_db_factory()


async def _fetch_nikkei(db, snap_date, run_id):
    """日経平均の終値を日次スナップショット（code N225）だけに
    保存する。失敗しても銘柄側の件数には影響させない。
    日経平均は残るYahoo依存として現状維持（#502）。"""
    try:
        async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=25) as ic:
            r = await ic.get("https://finance.yahoo.co.jp/quote/998407.O")
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            nprice, nfields = parse_index_page(r.text)
            if nprice is None or nprice <= 0:
                raise RuntimeError("index price not found in page")
            with db() as conn:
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
    """J-Quants反映と日経平均取得を1回実行する。lock は必須:
    手動取得と夜間バッチが同じロックを共有するため、呼び出し側
    (main.py の _fetch_lock) を渡すこと。"""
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
                holidays = _load_holidays(conn)
                refusal = _fetch_refusal(now, holidays)
                snap_date = _snapshot_date(now, holidays)
                if refusal is not None:
                    run_id = _record_refused_run(conn, note, refusal)
                    emit_event(
                        "fetch.refused", severity="WARNING", run_id=run_id,
                        kind=note, reason=refusal,
                    )
                    return
                run_id = _start_fetch_run(conn, note, len(targets))
            emit_event("fetch.started", run_id=run_id, kind=note,
                       total=len(targets))
            ok = ng = 0
            first_error = None
            try:
                try:
                    with analysis_db_conn(
                            _analysis_db_factory()) as analysis_conn, \
                            db() as conn:
                        result = apply_jquants_updates(
                            conn, analysis_conn, run_id=run_id,
                            progress=lambda code: _record_fetch_progress(
                                db, run_id, code))
                    ok = result["ok"]
                    ng = result["ng"]
                    first_error = result["first_error"]
                except Exception as e:
                    # 解析用DBが使えない場合は全件失敗として記録し、
                    # 日経平均の取得は続ける。
                    logger.exception("J-Quants apply failed (run %s)",
                                     run_id)
                    ng = len(targets)
                    first_error = f"{type(e).__name__}: {e}"[:120]
                    for target in targets:
                        _record_fetch_progress(db, run_id, target["code"])
                await _fetch_nikkei(db, snap_date, run_id)
            finally:
                await _finish_run(run_id, ok, ng, first_error, db=db)
            emit_event("fetch.finished", run_id=run_id, kind=note,
                       ok=ok, ng=ng)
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
