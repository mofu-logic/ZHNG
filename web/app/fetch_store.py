"""取得結果の保存と fetch run の記録。

fetch_service.py から切り出した（Issue #441）。スナップ
ショット・価格・配当マスタ自動更新の保存、取得対象の選定、
run の開始・進捗・完了・拒否の記録を持つ。配当予想の正は
J-Quants最新予想で、開示日も併せて保存する（#502）。
"""
import asyncio
import logging

from app.db import db as _default_db

logger = logging.getLogger("stock-app")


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
        " equity_ratio, dividend_disc_date, pbr_disc_date,"
        " equity_ratio_disc_date, market_cap_disc_date, roe,"
        " roe_disc_date)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        " ON CONFLICT (code, snap_date) DO UPDATE SET"
        " close_price=EXCLUDED.close_price,"
        " prev_close=EXCLUDED.prev_close,"
        " open_price=EXCLUDED.open_price, day_high=EXCLUDED.day_high,"
        " day_low=EXCLUDED.day_low, volume=EXCLUDED.volume,"
        " market_cap_m=EXCLUDED.market_cap_m,"
        " dividend_forecast=EXCLUDED.dividend_forecast,"
        " dividend_yield=EXCLUDED.dividend_yield, per=EXCLUDED.per,"
        " pbr=EXCLUDED.pbr, equity_ratio=EXCLUDED.equity_ratio,"
        " dividend_disc_date=EXCLUDED.dividend_disc_date,"
        " pbr_disc_date=EXCLUDED.pbr_disc_date,"
        " equity_ratio_disc_date=EXCLUDED.equity_ratio_disc_date,"
        " market_cap_disc_date=EXCLUDED.market_cap_disc_date,"
        " roe=EXCLUDED.roe, roe_disc_date=EXCLUDED.roe_disc_date",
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
            fields.get("配当予想開示日"),
            fields.get("PBR開示日"),
            fields.get("自己資本比率開示日"),
            fields.get("時価総額開示日"),
            fields.get("ROE（実績）"),
            fields.get("ROE開示日"),
        ),
    )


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
            " dividend_auto, dividend_disc_date)"
            " VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (code) DO UPDATE SET"
            " dividend_auto=EXCLUDED.dividend_auto,"
            " dividend_forecast=EXCLUDED.dividend_forecast,"
            " dividend_disc_date=EXCLUDED.dividend_disc_date",
            (code, div, div, fields.get("配当予想開示日")),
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
