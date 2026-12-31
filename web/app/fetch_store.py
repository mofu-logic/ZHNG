"""取得結果の保存と fetch run の記録。

fetch_service.py から切り出した（Issue #441）。登録時の
配当・指標の保存、取得対象の選定、run の開始・進捗・完了の
記録を持つ。現在値の保存はここでは行わない（現在値は
daily_snapshots の直近の終値から導出する）。夜間バッチの
配当予想の反映と配当変化の記録は jquants_apply が担う。
"""
import asyncio
import logging

from app.core.current_indicators import NO_FORECAST_PER_DISC_DATE
from app.core.dividend_forecast import latest_dividend
from app.db import db as _default_db

logger = logging.getLogger("stock-app")

_INDICATOR_FIELDS = (
    ("pbr", "PBR（実績）", "pbr_disc_date", "PBR開示日"),
    ("equity_ratio", "自己資本比率（実績）",
     "equity_ratio_disc_date", "自己資本比率開示日"),
    ("market_cap_m", "時価総額",
     "market_cap_disc_date", "時価総額開示日"),
    ("roe", "ROE（実績）", "roe_disc_date", "ROE開示日"),
)


def save_resolved_snapshot(conn, code, fields):
    """登録時に解決済みの配当・指標を日次スナップショットへ保存する。

    日次スナップショットが表示データのマスターデータという
    位置づけのため（Issue #577）、登録入口（候補・マスタ・
    保有・売買等）で解決した配当予想と指標は、夜間バッチを
    待たずに保存し、登録直後の空欄を作らない。最新行があれば
    その行へ反映し、行が無ければ開示日の行を作る（終値が無い
    ため現在値には影響しない）。指標は計算できない項目を
    NULLで上書きし、配当が解決できない場合は配当列に触らない
    （夜間バッチの反映と同じ形）。既存の配当の実効日が解決した
    開示日より新しい場合は、古い開示で上書きしない。利回り
    補完の価格入力は current_prices（終値のある直近行、#581）。
    """
    dividend = fields.get("1株配当（会社予想）")
    disc_date = fields.get("配当予想開示日")
    if dividend is not None and disc_date is not None:
        before = latest_dividend(conn, code)
        if before is not None and before["effective_date"] > disc_date:
            dividend = None
    indicators = {
        column: fields.get(key)
        for column, key, _date_column, _date_key in _INDICATOR_FIELDS}
    indicator_dates = {
        date_column: fields.get(date_key)
        for _column, _key, date_column, date_key in _INDICATOR_FIELDS}
    if dividend is None and all(
            value is None for value in indicators.values()):
        # 保存する値が無い。ただし最新行の指標を空欄へ戻す
        # 反映（計算できない項目のNULL上書き）は、行がある
        # 場合だけ従来どおり行う。
        if not conn.execute(
                "SELECT 1 FROM daily_snapshots WHERE code = %s"
                " LIMIT 1", (code,)).fetchone():
            return
    latest = conn.execute(
        "SELECT snap_date FROM daily_snapshots"
        " WHERE code = %s ORDER BY snap_date DESC LIMIT 1",
        (code,)).fetchone()
    yield_pct = fields.get("配当利回り（会社予想）")
    if dividend is not None and yield_pct is None:
        current = conn.execute(
            "SELECT price FROM current_prices WHERE code = %s",
            (code,)).fetchone()
        if current is not None and current["price"]:
            yield_pct = dividend / float(current["price"]) * 100
    values = dict(indicators, **indicator_dates)
    # PERは配当予想の有無と切り離して更新し、計算できない
    # 最新予想では古い値を残さない。予想自体が無い場合は印の
    # 日付で空欄を確定させる（Issue #948）。
    values.update(
        per=fields.get("PER（会社予想）"),
        per_disc_date=fields.get("PER開示日")
        or NO_FORECAST_PER_DISC_DATE)
    if dividend is not None:
        values.update(
            dividend_forecast=dividend,
            dividend_disc_date=disc_date,
            dividend_yield=yield_pct)
    columns = list(values)
    if latest is not None:
        sets = ", ".join(f"{column} = %s" for column in columns)
        conn.execute(
            f"UPDATE daily_snapshots SET {sets}"
            " WHERE code = %s AND snap_date = %s",
            (*values.values(), code, latest["snap_date"]))
        return
    discs = [d for d in [disc_date, fields.get("PER開示日"),
                         *indicator_dates.values()]
             if d is not None]
    snap_date = max(discs) if discs else None
    conn.execute(
        "INSERT INTO daily_snapshots(code, snap_date, "
        + ", ".join(columns)
        + ") VALUES (%s, COALESCE(%s, CURRENT_DATE), "
        + ", ".join("%s" for _ in columns)
        + ") ON CONFLICT (code, snap_date) DO UPDATE SET "
        + ", ".join(f"{column} = EXCLUDED.{column}"
                    for column in columns),
        (code, snap_date, *values.values()))


def _load_fetch_targets(conn):
    """取得対象（登録銘柄全体）をコード順に返す。"""
    return conn.execute(
        "SELECT code, market FROM stocks ORDER BY code"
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
