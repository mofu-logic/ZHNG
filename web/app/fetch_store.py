"""取得結果の保存と fetch run の記録。

fetch_service.py から切り出した（Issue #441）。候補登録時の
指標反映、取得対象の選定、run の開始・進捗・完了の記録を
持つ。現在値・配当予想の保存はここでは行わない（現在値は
daily_snapshots の直近の終値から導出し、配当予想の反映と
配当変化の記録は jquants_apply が担う）。
"""
import asyncio
import logging

from app.db import db as _default_db

logger = logging.getLogger("stock-app")


def _update_latest_snapshot_indicators(conn, code, fields):
    """既存の最新スナップショットへ指標と開示日だけを反映する。

    候補登録時は日次スナップショットを新規に書かない（#137）ため、
    株式相場表で取り込み済みの最新行がある場合だけ、その行の
    PBR・自己資本比率・時価総額・ROEと開示日を解決結果で
    上書きする。
    計算できない項目はNULLになる。行が無ければ何もしない。
    """
    conn.execute(
        "UPDATE daily_snapshots SET pbr = %s, pbr_disc_date = %s,"
        " equity_ratio = %s, equity_ratio_disc_date = %s,"
        " market_cap_m = %s, market_cap_disc_date = %s,"
        " roe = %s, roe_disc_date = %s"
        " WHERE code = %s AND snap_date = ("
        "  SELECT MAX(snap_date) FROM daily_snapshots"
        "  WHERE code = %s)",
        (fields.get("PBR（実績）"), fields.get("PBR開示日"),
         fields.get("自己資本比率（実績）"),
         fields.get("自己資本比率開示日"),
         fields.get("時価総額"), fields.get("時価総額開示日"),
         fields.get("ROE（実績）"), fields.get("ROE開示日"),
         code, code),
    )


def _load_fetch_targets(conn):
    """取得対象（保有銘柄＋購入候補）をコード順に返す。候補は
    配当マスタには入れない（呼び出し側で判定）。"""
    return conn.execute(
        "SELECT code, market FROM ("
        " SELECT DISTINCT h.code, s.market FROM holdings h"
        " JOIN stocks s ON s.code = h.code"
        " UNION"
        " SELECT c.code, s.market FROM candidates c"
        " JOIN stocks s ON s.code = c.code"
        ") ORDER BY code"
    ).fetchall()


def _start_fetch_run(conn, note, total):
    """取得を開始する run を記録し、run_id を返す。"""
    run_id = conn.execute(
        "INSERT INTO fetch_runs(started_at, note, total_count, done_count)"
        " VALUES (now(), %s, %s, 0) RETURNING id",
        (note, total),
    ).fetchone()["id"]
    conn.commit()
    return run_id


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
