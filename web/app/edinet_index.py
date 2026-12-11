"""EDINET開示書類インデックスの取得と検索（Issue #432 PR1）。

EDINET API v2 の書類一覧を日付単位で取得し、解析用DB
（stock_analysis）の edinet_documents へ蓄積する。取得は web 本体
とは別の compose サービス（edinet-index）が担い、APIキーはその
サービス側だけが持つ。web 側は解析用DBへの読み取り経路
（search_edinet_documents_from_env）だけを持つ。

構成の判断は docs/adr/011-edinet-analysis-service.md を参照。
解析用DBのスキーマは本体Alembicに入れず、ensure_schema が冪等に
作成する。書類本体の取得・抽出・AIツールはPR2の範囲。

ログ・例外・reason にAPIキー、Subscription-Key、クエリ付きURL、
DB接続URL／パスワードを含めない。httpx例外の文字列はクエリ付き
URLを含み得るため、そのまま出さない。
"""

import argparse
import asyncio
import json
import os
from contextlib import suppress
from datetime import date, datetime, time, timedelta
from functools import partial

import httpx
import psycopg
from psycopg.rows import dict_row

from app.observability import emit_event, setup_stdout_observability
from app.timezones import JST

DOCUMENTS_URL = "https://api.edinet-fsa.go.jp/api/v2/documents.json"
DEFAULT_INTERVAL_SECONDS = 1.0
# 初期構築と日次差分の排他に使うアドバイザリロックのキー。
ADVISORY_LOCK_KEY = 432001

_COLUMNS = (
    "doc_id", "edinet_code", "sec_code", "stock_code", "doc_type_code",
    "period_start", "period_end", "submit_datetime", "filer_name",
    "doc_description", "parent_doc_id", "csv_flag", "xbrl_flag",
    "legal_status", "withdrawal_status",
)

_UPSERT_SQL = (
    f"INSERT INTO edinet_documents({', '.join(_COLUMNS)})"
    f" VALUES ({', '.join(['%s'] * len(_COLUMNS))})"
    " ON CONFLICT(doc_id) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS[1:])
)


class _FetchFailure(Exception):
    """1日分の取得失敗。reason はキー等を含まない形に整えて持つ。"""


def _now_jst():
    return datetime.now(JST)


def normalize_stock_code(sec_code):
    """secCode を銘柄コードへ正規化する。

    5桁で末尾が "0" なら先頭4桁（例: "99990"→"9999"、
    "130A0"→"130A"）、4桁はそのまま、それ以外の非空は大文字化
    して保持する。None／空は None。
    """
    if sec_code is None:
        return None
    code = str(sec_code).strip().upper()
    if not code:
        return None
    if len(code) == 5 and code.endswith("0"):
        return code[:4]
    return code


def _parse_date(value):
    if not value:
        return None
    return date.fromisoformat(str(value))


def _parse_datetime(value):
    if not value:
        return None
    return datetime.strptime(
        str(value), "%Y-%m-%d %H:%M").replace(tzinfo=JST)


def parse_documents_payload(payload):
    """書類一覧APIの応答を蓄積用dictのリストへ変換する。

    全書類種別を保持し、種別では落とさない。形式が不正な場合は
    理由付き ValueError。任意項目の欠落は None（フラグは False）。
    """
    if not isinstance(payload, dict):
        raise ValueError("EDINET APIの応答がオブジェクトではありません")
    metadata = payload.get("metadata") or {}
    if str(metadata.get("status")) != "200":
        raise ValueError(
            f"EDINET APIがステータス{metadata.get('status')}を"
            f"返しました: {metadata.get('message') or ''}".rstrip())
    results = payload.get("results")
    if not isinstance(results, list):
        raise ValueError("EDINET APIの応答に書類一覧（results）がありません")
    rows = []
    for item in results:
        if not isinstance(item, dict) or not item.get("docID"):
            raise ValueError("docIDのない書類が含まれています")
        rows.append({
            "doc_id": item["docID"],
            "edinet_code": item.get("edinetCode"),
            "sec_code": item.get("secCode"),
            "stock_code": normalize_stock_code(item.get("secCode")),
            "doc_type_code": item.get("docTypeCode"),
            "period_start": _parse_date(item.get("periodStart")),
            "period_end": _parse_date(item.get("periodEnd")),
            "submit_datetime": _parse_datetime(item.get("submitDateTime")),
            "filer_name": item.get("filerName"),
            "doc_description": item.get("docDescription"),
            "parent_doc_id": item.get("parentDocID"),
            "csv_flag": item.get("csvFlag") == "1",
            "xbrl_flag": item.get("xbrlFlag") == "1",
            "legal_status": item.get("legalStatus"),
            "withdrawal_status": item.get("withdrawalStatus"),
        })
    return rows


def ensure_schema(conn):
    """解析用DBのテーブルを冪等に作成する（本体Alembicには入れない）。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edinet_documents ("
        " doc_id text PRIMARY KEY,"
        " edinet_code text,"
        " sec_code text,"
        " stock_code text,"
        " doc_type_code text,"
        " period_start date,"
        " period_end date,"
        " submit_datetime timestamptz,"
        " filer_name text,"
        " doc_description text,"
        " parent_doc_id text,"
        " csv_flag boolean NOT NULL DEFAULT false,"
        " xbrl_flag boolean NOT NULL DEFAULT false,"
        " legal_status text,"
        " withdrawal_status text"
        ")")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS edinet_documents_stock_code_idx"
        " ON edinet_documents(stock_code)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edinet_index_progress ("
        " id integer PRIMARY KEY,"
        " last_fetched_date date,"
        " updated_at timestamptz"
        ")")
    # 財務系列のテーブルも同じ入口で作る（スキーマ作成の入口を
    # 1つに保つ）。循環importを避けるため遅延importする。
    from app.edinet_financials import ensure_financial_schema
    ensure_financial_schema(conn)


def search_edinet_documents(conn, stock_code, doc_type_codes=None):
    """銘柄コードで書類を検索する（提出日時の降順）。

    stock_code は正規化して照合するため、小文字・5桁末尾0の形でも
    引ける。doc_type_codes 指定時はその種別だけに絞る。
    """
    sql = (
        f"SELECT {', '.join(_COLUMNS)} FROM edinet_documents"
        " WHERE stock_code = %s")
    params = [normalize_stock_code(stock_code)]
    if doc_type_codes is not None:
        sql += " AND doc_type_code = ANY(%s)"
        params.append(list(doc_type_codes))
    sql += " ORDER BY submit_datetime DESC NULLS LAST, doc_id"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _unavailable(reason):
    return {"status": "unavailable", "reason": reason, "documents": []}


def search_edinet_documents_from_env(stock_code, doc_type_codes=None):
    """web側の読み取り経路。未設定・接続不可でも例外を投げない。"""
    url = os.environ.get("ANALYSIS_DATABASE_URL")
    if not url:
        return _unavailable(
            "ANALYSIS_DATABASE_URL が未設定のため"
            "EDINETインデックスを検索できません")
    try:
        with psycopg.connect(
                url, row_factory=dict_row, connect_timeout=5) as conn:
            documents = search_edinet_documents(
                conn, stock_code, doc_type_codes)
    except Exception:
        # 接続URL・パスワードを含む例外文字列は出さない。
        return _unavailable(
            "解析用DBへ接続できないか、EDINETインデックスが"
            "未作成のため検索できません")
    return {"status": "ok", "documents": documents}


def _safe_reason(reason, api_key):
    """reason からキーとキー名を取り除く。"""
    return reason.replace(api_key, "***").replace("Subscription-Key", "***")


async def _fetch_day(client, day, api_key):
    try:
        response = await client.get(DOCUMENTS_URL, params={
            "date": day.isoformat(),
            "type": "2",
            "Subscription-Key": api_key,
        })
    except httpx.HTTPError as e:
        raise _FetchFailure(
            f"EDINET APIへの接続に失敗しました（{type(e).__name__}）")
    if response.status_code != 200:
        raise _FetchFailure(
            f"EDINET APIがHTTP {response.status_code}を返しました")
    try:
        payload = response.json()
    except ValueError:
        raise _FetchFailure("EDINET APIの応答がJSONではありません")
    try:
        return parse_documents_payload(payload)
    except ValueError as e:
        raise _FetchFailure(_safe_reason(str(e), api_key))


def _store_day(conn, documents, day):
    for doc in documents:
        conn.execute(_UPSERT_SQL, [doc[c] for c in _COLUMNS])
    conn.execute(
        "INSERT INTO edinet_index_progress"
        "(id, last_fetched_date, updated_at) VALUES (1, %s, now())"
        " ON CONFLICT(id) DO UPDATE SET"
        " last_fetched_date = EXCLUDED.last_fetched_date,"
        " updated_at = now()",
        (day,))


def _summary(status, fetched_days, stored_documents,
             from_date, to_date, reason):
    return {
        "status": status,
        "fetched_days": fetched_days,
        "stored_documents": stored_documents,
        "from_date": from_date,
        "to_date": to_date,
        "reason": reason,
    }


def _skipped(kind, to_date, reason):
    emit_event("edinet_index.skipped", severity="WARNING",
               kind=kind, reason=reason)
    return _summary("skipped", 0, 0, None, to_date, reason)


def _skipped_missing_env(kind, to_date, name):
    return _skipped(
        kind, to_date, f"{name} が未設定のため取得をスキップしました")


def _db_failed(kind, day, exc, fetched_days=0, stored_documents=0,
               from_date=None, to_date=None):
    """解析用DBの失敗を、例外文字列を出さずに失敗として記録する。

    接続失敗の例外文字列には接続URL・パスワードが含まれ得るため、
    理由には例外の型名だけを含める。
    """
    reason = (
        "解析用DBへ接続できないか、蓄積に失敗しました"
        f"（{type(exc).__name__}）。"
        "解析用DBの作成と接続設定を確認してください")
    emit_event("edinet_index.failed", severity="ERROR", kind=kind,
               date=day.isoformat(), reason=reason)
    return _summary("failed", fetched_days, stored_documents,
                    from_date, to_date if to_date is not None else day,
                    reason)


def _ten_years_ago(today):
    try:
        return today.replace(year=today.year - 10)
    except ValueError:  # 2月29日は2月28日
        return today.replace(year=today.year - 10, month=2, day=28)


def _last_fetched_date(conn):
    row = conn.execute(
        "SELECT last_fetched_date FROM edinet_index_progress"
        " WHERE id = 1").fetchone()
    return row["last_fetched_date"] if row else None


async def _fetch_range(conn, kind, key, from_date, today,
                       interval_seconds, sleep_fn):
    """from_date から today まで1日ずつ取得・蓄積する。"""
    emit_event("edinet_index.started", kind=kind,
               from_date=from_date.isoformat(),
               to_date=today.isoformat())
    fetched_days = 0
    stored_documents = 0
    day = from_date
    async with httpx.AsyncClient(timeout=25) as client:
        while day <= today:
            if fetched_days:
                await sleep_fn(interval_seconds)
            try:
                documents = await _fetch_day(client, day, key)
            except _FetchFailure as e:
                conn.rollback()
                reason = str(e)
                emit_event("edinet_index.failed",
                           severity="ERROR", kind=kind,
                           date=day.isoformat(), reason=reason)
                return _summary("failed", fetched_days,
                                stored_documents, from_date,
                                today, reason)
            try:
                _store_day(conn, documents, day)
                conn.commit()
            except Exception as e:
                # 蓄積の失敗では進捗を進めず、その日を次回再試行する。
                conn.rollback()
                return _db_failed(
                    kind, day, e, fetched_days, stored_documents,
                    from_date, today)
            fetched_days += 1
            stored_documents += len(documents)
            day += timedelta(days=1)
    emit_event("edinet_index.finished", kind=kind,
               fetched_days=fetched_days,
               stored_documents=stored_documents)
    return _summary("ok", fetched_days, stored_documents,
                    from_date, today, None)


async def _sync(kind, *, db, api_key, today, interval_seconds, sleep):
    today = today or _now_jst().date()
    key = os.environ.get("EDINET_API_KEY") if api_key is None else api_key
    if not key:
        return _skipped_missing_env(kind, today, "EDINET_API_KEY")
    factory = db
    if factory is None:
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            return _skipped_missing_env(
                kind, today, "ANALYSIS_DATABASE_URL")
        factory = partial(psycopg.connect, url, row_factory=dict_row,
                          connect_timeout=5)
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    # 失敗・スキップでも例外は投げない契約のため、接続・スキーマ
    # 作成・ロック・蓄積・ロック解除の失敗はすべて失敗として返す。
    conn = None
    try:
        conn = factory()
        ensure_schema(conn)
        conn.commit()
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(%s) AS locked",
            (ADVISORY_LOCK_KEY,)).fetchone()["locked"]
        if not locked:
            return _skipped(
                kind, today,
                "別のEDINETインデックス取得が実行中のため"
                "スキップしました")
        try:
            progress = _last_fetched_date(conn)
            if kind == "daily" and progress is None:
                return _skipped(
                    kind, today,
                    "初期構築が未実施のため日次差分をスキップしました")
            # 前回取得日を含めて再取得する（当日中に提出された書類を
            # 翌日の再取得で拾うため。再取得は冪等）。
            from_date = progress if progress is not None \
                else _ten_years_ago(today)
            return await _fetch_range(
                conn, kind, key, from_date, today,
                interval_seconds, sleep_fn)
        finally:
            # 中断したトランザクションを戻してからロックを解除する
            # （コミット済みの場合は何も起きない）。
            with suppress(Exception):
                conn.rollback()
            conn.execute("SELECT pg_advisory_unlock(%s)",
                         (ADVISORY_LOCK_KEY,))
            conn.commit()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if conn is not None:
            with suppress(Exception):
                conn.rollback()
        return _db_failed(kind, today, e)
    finally:
        if conn is not None:
            with suppress(Exception):
                conn.close()


async def build_edinet_index(*, db=None, api_key=None, today=None,
                             interval_seconds=DEFAULT_INTERVAL_SECONDS,
                             sleep=None):
    """初期構築（過去10年分）またはその再開を1回実行する。"""
    return await _sync("initial", db=db, api_key=api_key, today=today,
                       interval_seconds=interval_seconds, sleep=sleep)


async def sync_edinet_index_daily(*, db=None, api_key=None, today=None,
                                  interval_seconds=DEFAULT_INTERVAL_SECONDS,
                                  sleep=None):
    """日次差分を1回実行する（前回取得日を含めて当日まで）。"""
    return await _sync("daily", db=db, api_key=api_key, today=today,
                       interval_seconds=interval_seconds, sleep=sleep)


def next_daily_sync_at(now):
    """次の01:00 JSTを返す。"""
    now = now.astimezone(JST)
    candidate = now.replace(hour=1, minute=0, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def _job_loop_report(summary):
    """ジョブ処理の summary から記録すべきイベントを作る。

    failed／skipped で理由がある場合だけ返す。個別ジョブの失敗
    （理由なしの failed）は job_failed で記録済みのため重ねない。
    理由は process_pending_jobs がキー等を含まない形に整えている。
    """
    status = summary["status"]
    reason = summary.get("reason")
    if status not in ("failed", "skipped") or not reason:
        return None
    return (f"edinet_financials.job_loop_{status}",
            "ERROR" if status == "failed" else "WARNING",
            reason,
            {"status": status,
             "processed": summary.get("processed", 0),
             "succeeded": summary.get("succeeded", 0),
             "failed": summary.get("failed", 0)})


async def _job_loop(*, db, api_key, interval_seconds, sleep,
                    job_poll_seconds, job_sleep):
    """財務系列の抽出ジョブを常駐ループと並行して処理する。

    ジョブ処理の失敗で常駐ループを落とさない。失敗・スキップは
    理由付きで記録するが、短い間隔のポーリングで同じ理由を
    繰り返し出さないよう、直前と同じ記録は抑制する（状態が
    変われば再び記録する）。
    """
    from app.edinet_financials import process_pending_jobs
    last_reported = None
    while True:
        report = None
        try:
            summary = await process_pending_jobs(
                db=db, api_key=api_key,
                interval_seconds=interval_seconds, sleep=sleep)
            report = _job_loop_report(summary)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            report = ("edinet_financials.job_loop_failed", "ERROR",
                      type(e).__name__, {"status": "failed"})
        key = report[:3] if report is not None else None
        if report is not None and key != last_reported:
            event, severity, reason, attrs = report
            emit_event(event, severity=severity, reason=reason,
                       **attrs)
        last_reported = key
        await job_sleep(job_poll_seconds)


async def serve(*, db=None, api_key=None,
                interval_seconds=DEFAULT_INTERVAL_SECONDS,
                sleep=None, now_fn=None, max_cycles=None,
                job_poll_seconds=5, job_sleep=None):
    """常駐ループ。起動時に初期構築（再開含む）、以後は毎日01:00に
    日次差分を実行する。1回の失敗・スキップでループを落とさない。

    初期構築が完了していない間（進捗なしで失敗した場合を含む）は、
    日次差分ではなく初期構築を翌周期に再試行する。日次差分は進捗が
    無いとスキップするため、そのままでは再試行の経路が消えてしまう。
    """
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    now = now_fn if now_fn is not None else _now_jst
    # 初期構築・日次差分の待ち時間にも抽出ジョブを処理する。
    job_task = asyncio.create_task(_job_loop(
        db=db, api_key=api_key, interval_seconds=interval_seconds,
        sleep=sleep_fn, job_poll_seconds=job_poll_seconds,
        job_sleep=job_sleep if job_sleep is not None else asyncio.sleep))
    try:
        await _serve_cycles(
            db=db, api_key=api_key, interval_seconds=interval_seconds,
            sleep_fn=sleep_fn, now=now, max_cycles=max_cycles)
    finally:
        job_task.cancel()
        with suppress(asyncio.CancelledError):
            await job_task


async def _serve_cycles(*, db, api_key, interval_seconds, sleep_fn,
                        now, max_cycles):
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


def main(argv=None):
    """python -m app.edinet_index の入口。成功0・失敗／スキップ1。"""
    parser = argparse.ArgumentParser(
        description="EDINET開示書類インデックスの取得")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
            ("build", "初期構築（過去10年分）または再開を1回実行する"),
            ("sync-daily", "日次差分を1回実行する"),
            ("serve", "常駐し、初期構築の再開と日次差分を行う")):
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--interval-seconds", type=float,
                         default=DEFAULT_INTERVAL_SECONDS,
                         help="リクエスト間隔（秒）")
    args = parser.parse_args(argv)
    # 構造化ログは標準出力へだけ出す（本体DBの app_logs へは書かない）。
    setup_stdout_observability()
    if args.command == "serve":
        asyncio.run(serve(interval_seconds=args.interval_seconds))
        return 0
    run = build_edinet_index if args.command == "build" \
        else sync_edinet_index_daily
    summary = asyncio.run(run(interval_seconds=args.interval_seconds))
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if summary["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
