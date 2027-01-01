"""別書類種別（発行者提出・第三者提出）の取得と蓄積。

発行者提出分は Issue #978、第三者提出分は Issue #983。

解析サービス側（analysis-index）が、蓄積対象の銘柄の対象書類
をインデックスから引いて書類CSV（type=5）を取得し、全行を
解析用DBへ書類単位で蓄積する。第三者提出分の過去分は、対応
付けに要る発行会社・対象会社のEDINETコードがインデックスに
無いため、先に提出日単位で書類一覧を再取得して埋める
（進捗は動かさない。再実行は未埋め分から続く）。有報の
財務系列の抽出とは別経路・別の排他キーで進め、待機中の財務抽出ジョブが入ったら
譲る。1書類ごとにコミットするため、途中停止しても蓄積済み分
は残り、再実行は未着手分から続く。

取得できない書類は状態を記録して次へ進む。閲覧期間切れ等で
恒常的に取れないもの（unavailable）は再試行せず、一時失敗
（failed）は間隔を空けて再試行する。CSVなし・取下げ等も
状態として記録し、充足の分母から落とさない。

ログ・例外・reason にAPIキー、Subscription-Key、クエリ付き
URL、DB接続URL／パスワードを含めない。
"""

import argparse
import asyncio
import json
import os
from contextlib import suppress
from functools import partial

import httpx
import psycopg
from psycopg.rows import dict_row

from app.edinet_documents import (
    _COLUMNS,
    _UPSERT_SQL,
    ensure_index_columns,
    parse_documents_payload,
)
from app.edinet_issuer_csv import parse_issuer_document_zip
from app.edinet_issuer_store import (
    backfill_days,
    coverage,
    ensure_issuer_schema,
    has_pending_financial_jobs,
    not_backfilled,
    pending_count,
    select_pending_documents,
    store_document_result,
)
from app.observability import emit_event as _default_emit_event
from app.observability import setup_stdout_observability
from app.tuning import TUNING

DOCUMENT_URL = "https://api.edinet-fsa.go.jp/api/v2/documents/{doc_id}"
DOCUMENTS_URL = "https://api.edinet-fsa.go.jp/api/v2/documents.json"
DEFAULT_INTERVAL_SECONDS = 1.0
# 蓄積の排他キー。インデックス取得・財務抽出とは別にし、
# 並行して進められるようにする。
ISSUER_LOCK_KEY = 978001
# 1回の選定で取る件数。選定を繰り返すため上限の意味は無く、
# 譲る判定と残件数の確認を挟む粒度として使う。
_SELECT_BATCH = 100


def _summary(status, counts, remaining, yielded, reason,
             backfilled_days=0, not_backfilled_count=None):
    return {"status": status, **counts, "remaining": remaining,
            "yielded": yielded, "reason": reason,
            "backfilled_days": backfilled_days,
            "not_backfilled": not_backfilled_count}


def _empty_counts():
    return {"processed": 0, "succeeded": 0, "failed": 0,
            "unavailable": 0, "no_csv": 0, "withdrawn": 0}


async def process_issuer_documents(
        *, db=None, api_key=None,
        interval_seconds=DEFAULT_INTERVAL_SECONDS, sleep=None,
        max_documents=None, httpx_module=None, emit_event=None):
    """対象書類の蓄積を進める。待機中の財務抽出ジョブへ譲る。"""
    emit = emit_event if emit_event is not None \
        else _default_emit_event
    key = os.environ.get("EDINET_API_KEY") if api_key is None \
        else api_key
    if not key:
        return _summary(
            "skipped", _empty_counts(), None, False,
            "EDINET_API_KEY が未設定のため対象書類の蓄積を"
            "スキップしました")
    factory = db
    if factory is None:
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            return _summary(
                "skipped", _empty_counts(), None, False,
                "ANALYSIS_DATABASE_URL が未設定のため対象書類の"
                "蓄積をスキップしました")
        factory = partial(psycopg.connect, url, row_factory=dict_row,
                          connect_timeout=5)
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    http = httpx_module if httpx_module is not None else httpx
    conn = None
    try:
        conn = factory()
        ensure_issuer_schema(conn)
        ensure_index_columns(conn)
        conn.commit()
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(%s) AS locked",
            (ISSUER_LOCK_KEY,)).fetchone()["locked"]
        conn.commit()
        if not locked:
            return _summary(
                "skipped", _empty_counts(), None, False,
                "別の対象書類の蓄積が実行中のためスキップしました")
        try:
            return await _process_locked(
                conn, key, interval_seconds, sleep_fn,
                max_documents, http, emit)
        finally:
            with suppress(Exception):
                conn.rollback()
            conn.execute("SELECT pg_advisory_unlock(%s)",
                         (ISSUER_LOCK_KEY,))
            conn.commit()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if conn is not None:
            with suppress(Exception):
                conn.rollback()
        return _summary(
            "failed", _empty_counts(), None, False,
            "解析用DBへ接続できないか、対象書類の蓄積に"
            f"失敗しました（{type(e).__name__}）")
    finally:
        if conn is not None:
            with suppress(Exception):
                conn.close()


async def _process_locked(conn, key, interval_seconds, sleep_fn,
                          max_documents, http, emit):
    counts = _empty_counts()
    state = {"fetched": 0}
    yielded = False
    backfilled_days = 0
    backfill_reason = None
    async with http.AsyncClient(
            timeout=TUNING.edinet_financial_jobs.timeout_seconds
    ) as client:
        backfilled_days, backfill_reason, yielded = await _backfill(
            conn, client, key, interval_seconds, sleep_fn, state,
            http, emit)
        while not yielded and (max_documents is None
                or counts["processed"] < max_documents):
            limit = _SELECT_BATCH
            if max_documents is not None:
                limit = min(limit,
                            max_documents - counts["processed"])
            documents = select_pending_documents(conn, limit)
            conn.commit()
            if not documents:
                break
            for doc in documents:
                if counts["processed"] and \
                        has_pending_financial_jobs(conn):
                    conn.commit()
                    yielded = True
                    break
                status = await _accumulate_one(
                    conn, client, key, doc, interval_seconds,
                    sleep_fn, state, http, emit)
                counts["processed"] += 1
                counts[{"ok": "succeeded"}.get(status, status)] += 1
            if yielded:
                break
    remaining = pending_count(conn)
    not_backfilled_count = sum(
        row["documents"] for row in not_backfilled(conn))
    conn.commit()
    if counts["processed"] or backfilled_days:
        emit("edinet_issuer_documents.processed",
             processed=counts["processed"],
             succeeded=counts["succeeded"], failed=counts["failed"],
             unavailable=counts["unavailable"],
             no_csv=counts["no_csv"], withdrawn=counts["withdrawn"],
             remaining=remaining, yielded=yielded,
             backfilled_days=backfilled_days,
             not_backfilled=not_backfilled_count)
    return _summary(
        "failed" if counts["failed"] or backfill_reason else "ok",
        counts, remaining, yielded, backfill_reason,
        backfilled_days=backfilled_days,
        not_backfilled_count=not_backfilled_count)


async def _backfill(conn, client, key, interval_seconds, sleep_fn,
                    state, http, emit):
    """過去分の発行会社・対象会社コードを書類一覧の再取得で埋める。

    提出日単位で取得し、その日の全書類を upsert する（日次
    差分の進捗は動かさない）。待機中の財務抽出ジョブが
    あれば譲る。失敗したら理由を返し、対応付け済み分の
    蓄積は呼び出し側で続ける。次回実行は未埋め分から続く。
    （埋めた日数, 失敗理由, 譲ったか）を返す。
    """
    days = backfill_days(conn)
    conn.commit()
    done = 0
    for day in days:
        if has_pending_financial_jobs(conn):
            conn.commit()
            return done, None, True
        if state["fetched"]:
            await sleep_fn(interval_seconds)
        state["fetched"] += 1
        reason = await _backfill_one_day(
            conn, client, key, day, http)
        if reason is not None:
            emit("edinet_issuer_documents.backfill_failed",
                 severity="WARNING", date=day.isoformat(),
                 reason=reason)
            return done, reason, False
        done += 1
    return done, None, False


async def _backfill_one_day(conn, client, key, day, http):
    """1日分の書類一覧を再取得して蓄積する。失敗理由か None。"""
    try:
        response = await client.get(DOCUMENTS_URL, params={
            "date": day.isoformat(), "type": "2",
            "Subscription-Key": key})
    except http.HTTPError as e:
        return ("EDINET APIへの接続に失敗しました"
                f"（{type(e).__name__}、{day.isoformat()} の"
                "書類一覧の再取得）")
    if response.status_code != 200:
        return (f"EDINET APIがHTTP {response.status_code}を"
                f"返しました（{day.isoformat()} の書類一覧の再取得）")
    try:
        documents = parse_documents_payload(response.json())
    except ValueError as e:
        reason = str(e).replace(key, "***").replace(
            "Subscription-Key", "***")
        return f"{reason}（{day.isoformat()} の書類一覧の再取得）"
    for doc in documents:
        conn.execute(_UPSERT_SQL, [doc[c] for c in _COLUMNS])
    conn.execute(
        "INSERT INTO edinet_document_list_backfill"
        "(day, document_count) VALUES (%s, %s)"
        " ON CONFLICT(day) DO UPDATE SET"
        " document_count = EXCLUDED.document_count,"
        " fetched_at = now()",
        (day, len(documents)))
    conn.commit()
    return None


async def _accumulate_one(conn, client, key, doc, interval_seconds,
                          sleep_fn, state, http, emit):
    """書類1件を蓄積して状態を返す。結果は都度コミットする。"""
    if not doc["csv_flag"]:
        store_document_result(
            conn, doc, "no_csv",
            "書類CSVが無いため蓄積できません", [], attempted=False)
        conn.commit()
        return "no_csv"
    if doc.get("withdrawal_status") not in (None, "", "0") \
            or doc.get("legal_status") == "0":
        store_document_result(
            conn, doc, "withdrawn",
            "取下げ等のため取得対象にしません", [], attempted=False)
        conn.commit()
        return "withdrawn"
    status, reason, rows = await _fetch_and_parse(
        client, key, doc, interval_seconds, sleep_fn, state, http)
    store_document_result(
        conn, doc, status, reason, rows, attempted=True)
    conn.commit()
    if status in ("failed", "unavailable"):
        emit("edinet_issuer_documents.document_not_stored",
             severity="WARNING", doc_id=doc["doc_id"],
             doc_type_code=doc["doc_type_code"], status=status,
             reason=reason)
    return status


async def _fetch_and_parse(client, key, doc, interval_seconds,
                           sleep_fn, state, http):
    """書類CSVを取得・解析し、（状態, 理由, 行）を返す。"""
    if state["fetched"]:
        await sleep_fn(interval_seconds)
    state["fetched"] += 1
    try:
        response = await client.get(
            DOCUMENT_URL.format(doc_id=doc["doc_id"]),
            params={"type": "5", "Subscription-Key": key})
    except http.HTTPError as e:
        return "failed", (
            "EDINET APIへの接続に失敗しました"
            f"（{type(e).__name__}、書類 {doc['doc_id']}）"), []
    if response.status_code == 404:
        return "unavailable", (
            "EDINET APIがHTTP 404を返しました"
            f"（書類 {doc['doc_id']}）"), []
    if response.status_code != 200:
        return "failed", (
            f"EDINET APIがHTTP {response.status_code}を返しました"
            f"（書類 {doc['doc_id']}）"), []
    content_type = (response.headers.get("Content-Type") or "").lower()
    if "json" in content_type:
        # 閲覧期間切れの書類はHTTP 200でエラーJSONが返る
        # （2027-01-01実測。metadata.status 404）。
        if _json_error_status(response) == "404":
            return "unavailable", (
                "EDINET APIが書類ではなくエラーを返しました"
                f"（ステータス404、書類 {doc['doc_id']}）"), []
        return "failed", (
            "EDINET APIが書類ではなくエラーを返しました"
            f"（書類 {doc['doc_id']}）"), []
    try:
        rows = parse_issuer_document_zip(response.content)
    except ValueError as e:
        return "failed", f"{e}（書類 {doc['doc_id']}）", []
    return "ok", None, rows


def _json_error_status(response):
    try:
        return str((response.json().get("metadata") or {})
                   .get("status"))
    except Exception:
        return ""


def main(argv=None):
    """python -m app.edinet_issuer_jobs の入口。

    process は蓄積を進め、coverage は充足を表示する。
    成功0・失敗／スキップ1。
    """
    parser = argparse.ArgumentParser(
        description="別書類種別（発行者提出・第三者提出）の蓄積")
    subparsers = parser.add_subparsers(dest="command", required=True)
    process = subparsers.add_parser(
        "process", help="対象書類の蓄積を進める")
    process.add_argument("--max-documents", type=int, default=None,
                         help="処理する書類数の上限")
    process.add_argument("--interval-seconds", type=float,
                         default=DEFAULT_INTERVAL_SECONDS,
                         help="リクエスト間隔（秒）")
    subparsers.add_parser("coverage", help="充足を表示する")
    args = parser.parse_args(argv)
    setup_stdout_observability()
    if args.command == "coverage":
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            print(json.dumps(
                {"status": "skipped",
                 "reason": "ANALYSIS_DATABASE_URL が未設定です"},
                ensure_ascii=False))
            return 1
        with psycopg.connect(
                url, row_factory=dict_row, connect_timeout=5) as conn:
            ensure_index_columns(conn)
            result = {"coverage": coverage(conn),
                      "not_backfilled": not_backfilled(conn)}
        print(json.dumps(result, ensure_ascii=False, default=str))
        return 0
    summary = asyncio.run(process_issuer_documents(
        interval_seconds=args.interval_seconds,
        max_documents=args.max_documents))
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if summary["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
