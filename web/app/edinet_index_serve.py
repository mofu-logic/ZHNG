"""EDINETインデックスの常駐ループ（日次差分・抽出ジョブ・
発行者提出書類の蓄積）。

edinet_index.py から切り出した（Issue #441）。emit_event と
初期構築・日次差分の実体と datetime は入口（edinet_index.py）が
所有し、テストの差し替え接点を従来どおり効かせるため、呼び出し
時点で現在の実体を引数で渡す。
"""

import asyncio
from contextlib import suppress
from datetime import time, timedelta

from app.edinet_index_fetch import DEFAULT_INTERVAL_SECONDS
from app.timezones import JST


def next_daily_sync_at(now):
    """次の01:00 JSTを返す。"""
    now = now.astimezone(JST)
    candidate = now.replace(hour=1, minute=0, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def _job_loop_report(summary, prefix="edinet_financials"):
    """ジョブ処理の summary から記録すべきイベントを作る。

    failed／skipped で理由がある場合だけ返す。個別ジョブの失敗
    （理由なしの failed）は job_failed で記録済みのため重ねない。
    理由は処理側がキー等を含まない形に整えている。
    """
    status = summary["status"]
    reason = summary.get("reason")
    if status not in ("failed", "skipped") or not reason:
        return None
    return (f"{prefix}.job_loop_{status}",
            "ERROR" if status == "failed" else "WARNING",
            reason,
            {"status": status,
             "processed": summary.get("processed", 0),
             "succeeded": summary.get("succeeded", 0),
             "failed": summary.get("failed", 0)})


async def _job_loop(*, db, api_key, interval_seconds, sleep,
                    job_poll_seconds, job_sleep, emit_event,
                    issuer_process=None):
    """財務抽出ジョブと発行者提出書類の蓄積を並行して処理する。

    財務抽出を先に処理し、蓄積は待機中の財務抽出ジョブが
    入ったら譲る（edinet_issuer_jobs）。処理の失敗で常駐
    ループを落とさない。失敗・スキップは理由付きで記録するが、
    短い間隔のポーリングで同じ理由を繰り返し出さないよう、
    経路ごとに直前と同じ記録は抑制する（状態が変われば再び
    記録する）。issuer_process が None のときは蓄積を行わない
    （常駐ループの serve が実体を渡す）。
    """
    from app.edinet_financials import process_pending_jobs
    last_reported = {}
    while True:
        for prefix, process in (
                ("edinet_financials", process_pending_jobs),
                ("edinet_issuer_documents", issuer_process)):
            if process is None:
                continue
            report = None
            try:
                summary = await process(
                    db=db, api_key=api_key,
                    interval_seconds=interval_seconds, sleep=sleep)
                report = _job_loop_report(summary, prefix)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                report = (f"{prefix}.job_loop_failed", "ERROR",
                          type(e).__name__, {"status": "failed"})
            key = report[:3] if report is not None else None
            if report is not None and key != last_reported.get(prefix):
                event, severity, reason, attrs = report
                emit_event(event, severity=severity, reason=reason,
                           **attrs)
            last_reported[prefix] = key
        await job_sleep(job_poll_seconds)


async def serve(*, db=None, api_key=None,
                interval_seconds=DEFAULT_INTERVAL_SECONDS,
                sleep=None, now_fn=None, max_cycles=None,
                job_poll_seconds=5, job_sleep=None, emit_event,
                build_edinet_index, sync_edinet_index_daily,
                datetime):
    """常駐ループ。起動時に初期構築（再開含む）、以後は毎日01:00に
    日次差分を実行する。1回の失敗・スキップでループを落とさない。

    初期構築が完了していない間（進捗なしで失敗した場合を含む）は、
    日次差分ではなく初期構築を翌周期に再試行する。日次差分は進捗が
    無いとスキップするため、そのままでは再試行の経路が消えてしまう。
    """
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    now = now_fn
    from app.edinet_issuer_jobs import process_issuer_documents
    # 初期構築・日次差分の待ち時間にも抽出ジョブと蓄積を処理する。
    job_task = asyncio.create_task(_job_loop(
        db=db, api_key=api_key, interval_seconds=interval_seconds,
        sleep=sleep_fn, job_poll_seconds=job_poll_seconds,
        job_sleep=job_sleep if job_sleep is not None else asyncio.sleep,
        emit_event=emit_event,
        issuer_process=process_issuer_documents))
    try:
        await _serve_cycles(
            db=db, api_key=api_key, interval_seconds=interval_seconds,
            sleep_fn=sleep_fn, now=now, max_cycles=max_cycles,
            build_edinet_index=build_edinet_index,
            sync_edinet_index_daily=sync_edinet_index_daily,
            datetime=datetime)
    finally:
        job_task.cancel()
        with suppress(asyncio.CancelledError):
            await job_task


async def _serve_cycles(*, db, api_key, interval_seconds, sleep_fn,
                        now, max_cycles, build_edinet_index,
                        sync_edinet_index_daily, datetime):
    summary = await build_edinet_index(
        db=db, api_key=api_key, today=now().date(),
        interval_seconds=interval_seconds, sleep=sleep_fn)
    initial_done = summary["status"] == "ok"
    if initial_done:
        # 起動時の構築で当日分まで取得済みのため、初回の日次差分は
        # 翌日の01:00に行う（構築が長引いて過ぎていた場合は次の01:00）。
        target = max(
            datetime.combine(summary["to_date"] + timedelta(days=1),
                             time(1, 0), tzinfo=JST),
            next_daily_sync_at(now()))
    else:
        target = next_daily_sync_at(now())
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        current = now()
        await sleep_fn((target - current).total_seconds())
        if initial_done:
            await sync_edinet_index_daily(
                db=db, api_key=api_key, today=now().date(),
                interval_seconds=interval_seconds, sleep=sleep_fn)
        else:
            summary = await build_edinet_index(
                db=db, api_key=api_key, today=now().date(),
                interval_seconds=interval_seconds, sleep=sleep_fn)
            initial_done = summary["status"] == "ok"
        target = next_daily_sync_at(now())
        cycles += 1
