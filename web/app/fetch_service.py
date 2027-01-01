"""夜間バッチのパイプライン（取得本体と入口、#502）。

実行内容は蓄積分（配当予想・市場・業種など。銘柄名はEDINET
最新提出者名）の本体DBへの反映（jquants_apply.py）だけである。株価は株式
相場表取り込みが正で、このパイプラインでは終値を保存しない
ため、市場が開いている時間帯でも開始できる。

関心事ごとの実体は分割先モジュールに置く（Issue #441）。
- 価格の妥当性チェック: fetch_guard.py
- 保存・対象選定・run の記録: fetch_store.py
- スケジューラ: fetch_scheduler.py
- 取引日判定・祝日カレンダー: trading_calendar.py（#199）

db() と取得ロックは呼び出し側から注入する。ロックの実体は
main.py が持つ (_fetch_lock)。
"""

import logging
from datetime import datetime, timedelta

from app.analysis_db import analysis_db_conn, analysis_db_factory
from app.config import JST
from app.db import db as _default_db
from app.fetch_guard import (
    _price_plausibility_rejection as _price_plausibility_rejection,
)
from app.fetch_scheduler import next_run_at as next_run_at
from app.fetch_scheduler import scheduler as _scheduler_impl
from app.core.investment_trusts import (
    record_investment_trust_daily_total_if_started,
)
from app.fetch_store import (
    _finish_run as _finish_run,
    _load_fetch_targets,
    _record_fetch_progress,
    _start_fetch_run,
    save_resolved_snapshot as save_resolved_snapshot,
)
from app.jquants_apply import apply_jquants_updates
from app.observability import emit_event
from app.trading_calendar import _refresh_holidays_if_needed

__all__ = [
    "_price_plausibility_rejection", "fetch_all",
    "next_run_at", "save_resolved_snapshot", "scheduler",
]

logger = logging.getLogger("stock-app")


def _record_trust_daily(db, now):
    """投資信託の日次記録（前日分、Issue #980）。

    夜間バッチは01:00開始のため、その時点の合計を前日の記録と
    する。取得本体の成否に依らず記録し、失敗してもバッチ本体は
    止めない（翌日の記録で線はつながる）。
    """
    try:
        with db() as conn:
            record_investment_trust_daily_total_if_started(
                conn, now.date() - timedelta(days=1))
            conn.commit()
    except Exception:
        logger.exception("investment trust daily record failed")


def _analysis_db_factory():
    """解析用DB接続ファクトリ（テストが差し替える接点）。"""
    return analysis_db_factory()


async def fetch_all(note="manual", *, db=_default_db, lock):
    """蓄積データの反映を1回実行する。lock は必須で、呼び出し側
    (main.py の _fetch_lock) を渡すこと。"""
    if lock.locked():
        return
    async with lock:
        now = datetime.now(JST)
        if note in ("batch", "batch-retry"):
            _record_trust_daily(db, now)
        if note == "batch":
            await _refresh_holidays_if_needed(db, now)
        with db() as conn:
            targets = _load_fetch_targets(conn)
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
                # 解析用DBが使えない場合は全件失敗として記録する。
                logger.exception("J-Quants apply failed (run %s)",
                                 run_id)
                ng = len(targets)
                first_error = f"{type(e).__name__}: {e}"[:120]
                for target in targets:
                    _record_fetch_progress(db, run_id, target["code"])
        finally:
            await _finish_run(run_id, ok, ng, first_error, db=db)
        emit_event("fetch.finished", run_id=run_id, kind=note,
                   ok=ok, ng=ng)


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
