"""財務系列の抽出ジョブの処理（Issue #432、#437）。

解析サービス側で、ジョブ表の待機中依頼を取り、書類CSVを
取得・抽出して解析用DBへ保存する。HTTPとイベント記録は
呼び出し側（ファサード edinet_financials）から httpx_module／
emit_event として必ず受け取る（差し替え境界はファサード側に
残すため。既定引数で import 時点のモジュールを捕捉すると、
ファサード経由の差し替えが直接呼び出しで静かに無効になる）。

ログ・例外・reason にAPIキー、Subscription-Key、クエリ付きURL、
DB接続URL／パスワードを含めない。httpx例外の文字列はクエリ付き
URLを含み得るため、そのまま出さない。
"""

import asyncio
import os
from contextlib import suppress
from functools import partial

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.edinet_financial_csv import extract_main_csv, parse_financial_csv
from app.edinet_segment_label import (
    attach_segment_names,
    has_reportable_segment,
    parse_segment_labels,
)
from app.tuning import TUNING
from app.edinet_financial_items import EXTRACTION_MAPPING_VERSION
from app.edinet_financial_periods import (
    _build_annual_periods,
    _build_period,
    build_qualitative_snapshots,
)
from app.edinet_financial_selection import selected_entries
from app.edinet_financial_store import (
    _JOB_COLUMNS,
    _selected_doc_ids,
    _target_documents,
    ensure_financial_schema,
)

DOCUMENT_URL = "https://api.edinet-fsa.go.jp/api/v2/documents/{doc_id}"
DEFAULT_INTERVAL_SECONDS = 1.0
# ジョブ処理の排他キー。インデックス取得（ADVISORY_LOCK_KEY）とは
# 別にし、初期構築・日次差分の間もジョブを処理できるようにする。
FINANCIAL_LOCK_KEY = 432002


class _JobFailure(Exception):
    """ジョブ1件の失敗。reason はキー等を含まない形に整えて持つ。"""


async def process_pending_jobs(*, db=None, api_key=None,
                               interval_seconds=DEFAULT_INTERVAL_SECONDS,
                               sleep=None, httpx_module, emit_event):
    """解析サービス側のジョブ処理。待機中の依頼をすべて処理する。"""
    key = os.environ.get("EDINET_API_KEY") if api_key is None else api_key
    if not key:
        return _job_summary(
            "skipped", 0, 0, 0,
            "EDINET_API_KEY が未設定のため抽出をスキップしました")
    factory = db
    if factory is None:
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            return _job_summary(
                "skipped", 0, 0, 0,
                "ANALYSIS_DATABASE_URL が未設定のため"
                "抽出をスキップしました")
        factory = partial(psycopg.connect, url, row_factory=dict_row,
                          connect_timeout=5)
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    conn = None
    try:
        conn = factory()
        ensure_financial_schema(conn)
        conn.commit()
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(%s) AS locked",
            (FINANCIAL_LOCK_KEY,)).fetchone()["locked"]
        conn.commit()
        if not locked:
            return _job_summary(
                "skipped", 0, 0, 0,
                "別の財務系列の抽出が実行中のためスキップしました")
        try:
            return await _process_claimed_jobs(
                conn, key, interval_seconds, sleep_fn,
                httpx_module, emit_event)
        finally:
            with suppress(Exception):
                conn.rollback()
            conn.execute("SELECT pg_advisory_unlock(%s)",
                         (FINANCIAL_LOCK_KEY,))
            conn.commit()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if conn is not None:
            with suppress(Exception):
                conn.rollback()
        return _job_summary(
            "failed", 0, 0, 0,
            "解析用DBへ接続できないか、抽出に失敗しました"
            f"（{type(e).__name__}）")
    finally:
        if conn is not None:
            with suppress(Exception):
                conn.close()


def _job_summary(status, processed, succeeded, failed, reason):
    return {"status": status, "processed": processed,
            "succeeded": succeeded, "failed": failed, "reason": reason}


async def _process_claimed_jobs(conn, key, interval_seconds, sleep_fn,
                                httpx_module, emit_event):
    processed = succeeded = failed = 0
    state = {"fetched": 0}
    async with httpx_module.AsyncClient(
            timeout=TUNING.edinet_financial_jobs.timeout_seconds) as client:
        while True:
            job = _claim_job(conn, emit_event)
            if job is None:
                break
            processed += 1
            try:
                status, periods = await _extract_for_job(
                    conn, client, key, job, interval_seconds,
                    sleep_fn, state, httpx_module)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                conn.rollback()
                reason = (str(e) if isinstance(e, _JobFailure) else
                          f"財務系列の抽出に失敗しました"
                          f"（{type(e).__name__}）")
                _finish_job(conn, job, "failed", reason)
                conn.commit()
                emit_event("edinet_financials.job_failed",
                           severity="ERROR",
                           stock_code=job["stock_code"], reason=reason)
                failed += 1
            else:
                _finish_job(conn, job, "done", None)
                conn.commit()
                emit_event("edinet_financials.job_finished",
                           stock_code=job["stock_code"], status=status,
                           periods=periods)
                succeeded += 1
    return _job_summary(
        "failed" if failed else "ok", processed, succeeded, failed,
        None)


def _claim_job(conn, emit_event):
    """pending、または running のまま10分超古くなったジョブを取る。"""
    row = conn.execute(
        f"SELECT {', '.join(_JOB_COLUMNS)} FROM edinet_financial_jobs"
        " WHERE status = 'pending'"
        " OR (status = 'running'"
        "     AND updated_at < now() - interval '10 minutes')"
        " ORDER BY requested_at, id LIMIT 1 FOR UPDATE SKIP LOCKED"
    ).fetchone()
    if row is None:
        conn.commit()
        return None
    conn.execute(
        "UPDATE edinet_financial_jobs SET status = 'running',"
        " updated_at = now() WHERE id = %s", (row["id"],))
    conn.commit()
    job = dict(row)
    job["status"] = "running"
    emit_event("edinet_financials.job_started",
               stock_code=job["stock_code"])
    return job


def _finish_job(conn, job, status, reason):
    conn.execute(
        "UPDATE edinet_financial_jobs SET status = %s, reason = %s,"
        " updated_at = now() WHERE id = %s",
        (status, reason, job["id"]))


async def _extract_for_job(conn, client, key, job, interval_seconds,
                           sleep_fn, state, httpx_module):
    code = job["stock_code"]
    selected = _target_documents(conn, code)
    entries = selected_entries(selected)
    if not entries:
        reason = ("対象の開示書類（有価証券報告書・半期報告書）が"
                  "見つかりませんでした")
        _store_extraction(conn, code, "no_documents", reason, [], [],
                          [])
        return "no_documents", 0
    parsed = {}
    for entry in entries:
        for doc in [entry["document"], *entry["fallback_documents"]]:
            if doc["doc_id"] not in parsed:
                parsed[doc["doc_id"]] = await _fetch_and_parse(
                    client, key, doc, interval_seconds, sleep_fn, state,
                    httpx_module)
    annual = _build_annual_periods(selected["annual"], parsed)
    interim = None
    if selected["interim"] is not None:
        interim = _build_period(
            selected["interim"], parsed, "current")
    # 定性情報は会計基準によらないため、財務系列が unsupported
    # でも履歴を保持し文脈へ供給する（#541）。半期報告書は
    # 入れない。
    qualitative = build_qualitative_snapshots(
        selected["annual"], parsed)
    annual, interim, unsupported_reason = _apply_standard_scope(
        annual, interim)
    if unsupported_reason is not None:
        _store_extraction(conn, code, "unsupported",
                          unsupported_reason,
                          _selected_doc_ids(selected), [], qualitative)
        return "unsupported", 0
    periods = [("annual", period) for period in annual]
    if interim is not None:
        periods.append(("interim", interim))
    _store_extraction(conn, code, "ok", None,
                      _selected_doc_ids(selected), periods, qualitative)
    return "ok", len(periods)


def _apply_standard_scope(annual, interim):
    """最新期間の会計基準に応じて表示する期間を絞る（Issue #437）。

    最新がIFRSならIFRS期間だけを表示し、移行前（日本基準・
    米国基準）の期間は欠損として期間自体を出さない。米国基準等で
    連結が取れる期間が1つも無い場合は、単体で補わず基準名付きの
    理由で unsupported にする。
    """
    periods = [*annual, *([interim] if interim is not None else [])]
    latest = max(periods, key=lambda p: p["period_end"])
    if latest["accounting_standard"] == "us_gaap" and not any(
            period["basis"] is not None for period in periods):
        reason = ("会計基準が米国基準（US GAAP）のため、"
                  "開示書類の財務系列を"
                  "取得できません（連結財務諸表の対象項目が"
                  "ありません）")
        return [], None, reason
    if latest["accounting_standard"] == "ifrs":
        annual = [p for p in annual
                  if p["accounting_standard"] == "ifrs"]
        if interim is not None and \
                interim["accounting_standard"] != "ifrs":
            interim = None
    return annual, interim, None


async def _fetch_document(client, key, doc, doc_type,
                          interval_seconds, sleep_fn, state,
                          httpx_module):
    """書類を1件取得する。取得間隔は書類・種別をまたいで守る。"""
    if state["fetched"]:
        await sleep_fn(interval_seconds)
    state["fetched"] += 1
    try:
        response = await client.get(
            DOCUMENT_URL.format(doc_id=doc["doc_id"]),
            params={"type": doc_type, "Subscription-Key": key})
    except httpx_module.HTTPError as e:
        raise _JobFailure(
            "EDINET APIへの接続に失敗しました"
            f"（{type(e).__name__}、書類 {doc['doc_id']}）") from e
    if response.status_code != 200:
        raise _JobFailure(
            f"EDINET APIがHTTP {response.status_code}を返しました"
            f"（書類 {doc['doc_id']}）")
    content_type = (response.headers.get("Content-Type") or "").lower()
    if "json" in content_type:
        raise _JobFailure(
            "EDINET APIが書類ではなくエラーを返しました"
            f"{_json_error_status(response)}（書類 {doc['doc_id']}）")
    return response.content


async def _fetch_and_parse(client, key, doc, interval_seconds,
                           sleep_fn, state, httpx_module):
    content = await _fetch_document(
        client, key, doc, "5", interval_seconds, sleep_fn, state,
        httpx_module)
    try:
        parsed = parse_financial_csv(extract_main_csv(content))
    except ValueError as e:
        raise _JobFailure(f"{e}（書類 {doc['doc_id']}）") from e
    # セグメントの日本語名は書類CSVに無いため、報告セグメント行
    # のある書類だけXBRL一式（type=1）のラベルファイルから引く
    # （#976）。取得失敗はジョブ失敗として再試行可能にし、名前
    # なしのまま対応表の版だけ進む状態を避ける。
    if has_reportable_segment(parsed["segment_sales"]):
        label_content = await _fetch_document(
            client, key, doc, "1", interval_seconds, sleep_fn,
            state, httpx_module)
        try:
            labels = parse_segment_labels(label_content)
        except ValueError as e:
            raise _JobFailure(
                f"{e}（書類 {doc['doc_id']}）") from e
        attach_segment_names(parsed["segment_sales"], labels)
    return parsed


def _json_error_status(response):
    try:
        status = (response.json().get("metadata") or {}).get("status")
    except Exception:
        return ""
    return f"（ステータス{status}）" if status else ""


def _store_extraction(conn, code, status, reason, doc_ids, periods,
                      qualitative_snapshots):
    # 財務系列は置き換えるが、定性情報の履歴は消さない（#541）。
    # 同じ書類の再取り込みは主キーで上書きし冪等にする。
    conn.execute(
        "DELETE FROM edinet_financial_series WHERE stock_code = %s",
        (code,))
    for kind, period in periods:
        conn.execute(
            "INSERT INTO edinet_financial_series"
            "(stock_code, period_kind, period_start, period_end, basis,"
            " accounting_standard, values, dividend_window,"
            " segment_sales, absent_items, source_doc_id,"
            " source_doc_description, source_submit_datetime)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " %s, %s)",
            (code, kind, period["period_start"], period["period_end"],
             period["basis"], period["accounting_standard"],
             Jsonb(period["values"]),
             Jsonb(period.get("dividend_window") or []),
             Jsonb(period.get("segment_sales") or
                   {"total_external_sales": None, "segments": []}),
             Jsonb(period["absent_items"]),
             period["source"]["doc_id"],
             period["source"]["doc_description"],
             period["source"]["submit_datetime"]))
    for snapshot in qualitative_snapshots:
        for item_key, item in snapshot["items"].items():
            # 構造化値は大株主（list）・従業員・所有者別状況・
            # 研究開発費・明細表（dict）で、文面だけの項目は
            # None（#943、#973）。
            structured = (
                Jsonb(item["structured"])
                if item.get("structured") is not None else None)
            conn.execute(
                "INSERT INTO edinet_qualitative_history"
                "(stock_code, item_key, source_doc_id,"
                " source_doc_description, source_submit_datetime,"
                " period_start, period_end, text_value,"
                " structured_value)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (stock_code, item_key, source_doc_id)"
                " DO UPDATE SET"
                " source_doc_description ="
                " EXCLUDED.source_doc_description,"
                " source_submit_datetime ="
                " EXCLUDED.source_submit_datetime,"
                " period_start = EXCLUDED.period_start,"
                " period_end = EXCLUDED.period_end,"
                " text_value = EXCLUDED.text_value,"
                " structured_value = EXCLUDED.structured_value,"
                " extracted_at = now()",
                (code, item_key, snapshot["source"]["doc_id"],
                 snapshot["source"]["doc_description"],
                 snapshot["source"]["submit_datetime"],
                 snapshot["period_start"], snapshot["period_end"],
                 item["text"], structured))
    conn.execute(
        "INSERT INTO edinet_financial_extractions"
        "(stock_code, status, reason, source_doc_ids, mapping_version)"
        " VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT(stock_code) DO UPDATE SET"
        " status = EXCLUDED.status, reason = EXCLUDED.reason,"
        " source_doc_ids = EXCLUDED.source_doc_ids,"
        " mapping_version = EXCLUDED.mapping_version,"
        " extracted_at = now()",
        (code, status, reason, Jsonb(doc_ids),
         EXTRACTION_MAPPING_VERSION))
