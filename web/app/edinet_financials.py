"""EDINET開示書類の財務系列の抽出（Issue #432 PR2）。

解析サービス側（edinet-index）が書類CSV（type=5）を取得・抽出し、
解析用DBへキャッシュする。web側（AI相談ツール）は解析用DBへ
銘柄コードで問い合わせるだけとし、APIキーをwebに渡さない。
抽出はオンデマンドで、ジョブ表（edinet_financial_jobs）経由で
依頼を受け、常駐ループと並行して処理する。

ログ・例外・reason にAPIキー、Subscription-Key、クエリ付きURL、
DB接続URL／パスワードを含めない。httpx例外の文字列はクエリ付き
URLを含み得るため、そのまま出さない。
"""

import asyncio
import csv
import io
import os
import zipfile
from contextlib import suppress
from datetime import timedelta
from functools import partial

import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.edinet_index import normalize_stock_code, search_edinet_documents
from app.observability import emit_event

DOCUMENT_URL = "https://api.edinet-fsa.go.jp/api/v2/documents/{doc_id}"
DEFAULT_INTERVAL_SECONDS = 1.0
# ジョブ処理の排他キー。インデックス取得（ADVISORY_LOCK_KEY）とは
# 別にし、初期構築・日次差分の間もジョブを処理できるようにする。
FINANCIAL_LOCK_KEY = 432002

# 項目キー→要素ID。1年内償還予定社債は実物CSVで
# CurrentPortionOfBonds であることを確認済み（2026-12-11）。
ITEM_ELEMENTS = {
    "operating_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInOperatingActivities",
    "investing_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInInvestmentActivities",
    "financing_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInFinancingActivities",
    "capex_tangible":
        "jppfs_cor:PurchaseOfPropertyPlantAndEquipmentInvCF",
    "capex_intangible":
        "jppfs_cor:PurchaseOfIntangibleAssetsInvCF",
    "depreciation_amortization":
        "jppfs_cor:DepreciationAndAmortizationOpeCF",
    "net_sales": "jppfs_cor:NetSales",
    "operating_income": "jppfs_cor:OperatingIncome",
    "profit_attributable_to_owners":
        "jppfs_cor:ProfitLossAttributableToOwnersOfParent",
    "cash_and_cash_equivalents": "jppfs_cor:CashAndCashEquivalents",
    "cash_and_deposits": "jppfs_cor:CashAndDeposits",
    "net_assets": "jppfs_cor:NetAssets",
    "shareholders_equity": "jppfs_cor:ShareholdersEquity",
    "dividends_paid": "jppfs_cor:CashDividendsPaidFinCF",
    "short_term_loans": "jppfs_cor:ShortTermLoansPayable",
    "current_portion_of_long_term_loans":
        "jppfs_cor:CurrentPortionOfLongTermLoansPayable",
    "long_term_loans": "jppfs_cor:LongTermLoansPayable",
    "current_portion_of_bonds": "jppfs_cor:CurrentPortionOfBonds",
    "bonds_payable": "jppfs_cor:BondsPayable",
}
_ELEMENT_ITEMS = {element: key for key, element in ITEM_ELEMENTS.items()}

_CSV_HEADER = ["要素ID", "項目名", "コンテキストID", "相対年度",
               "連結・個別", "期間・時点", "ユニットID", "単位", "値"]
_CONTEXT_PERIODS = {
    "CurrentYearDuration": "current",
    "CurrentYearInstant": "current",
    "Prior1YearDuration": "prior",
    "Prior1YearInstant": "prior",
    "InterimDuration": "current",
    "InterimInstant": "current",
    "Prior1InterimDuration": "prior",
    "Prior1InterimInstant": "prior",
}
_ANNUAL_TYPES = ("120", "130")
_INTERIM_TYPES = ("160", "170")
_JOB_COLUMNS = ("id", "stock_code", "status", "reason",
                "requested_at", "updated_at")


class _JobFailure(Exception):
    """ジョブ1件の失敗。reason はキー等を含まない形に整えて持つ。"""


def parse_financial_csv(content):
    """書類CSV（type=5の本体）から財務項目を抽出する純粋関数。

    連結行があれば連結だけを使い、無ければ単体を使う（混ぜない）。
    値「－」は行ありの None、行自体が無い項目は absent_items に
    入れる（有利子負債の「行なし」を0や取得失敗と区別するため）。
    """
    try:
        text = content.decode("utf-16")
    except (UnicodeDecodeError, AttributeError) as e:
        raise ValueError(
            "書類CSVをUTF-16として読み取れませんでした") from e
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    if not rows or [cell.strip() for cell in rows[0]] != _CSV_HEADER:
        raise ValueError("書類CSVのヘッダが想定の形式ではありません")
    # (basis, period, item) -> 値。重複行は排除し、食い違う重複は失敗。
    found = {}
    has_ifrs = False
    for row in rows[1:]:
        if not row or not any(cell.strip() for cell in row):
            continue
        if len(row) < len(_CSV_HEADER):
            raise ValueError("書類CSVの行の列数が不足しています")
        element, context, unit, value = row[0], row[2], row[6], row[8]
        if element.startswith("jpigp_cor:"):
            has_ifrs = True
        item = _ELEMENT_ITEMS.get(element)
        if item is None or unit != "JPY":
            continue
        basis, period = _context_basis_period(context)
        if basis is None:
            continue
        parsed = _parse_value(value)
        key = (basis, period, item)
        if key in found and found[key] != parsed:
            raise ValueError(
                f"書類CSVに値の食い違う重複行があります（{element}）")
        found[key] = parsed
    if any(basis == "consolidated" for basis, _, _ in found):
        basis = "consolidated"
    elif found:
        basis = "non_consolidated"
    else:
        basis = None
    result = {
        "accounting_standard": (
            "japanese" if found else "ifrs" if has_ifrs else "unknown"),
        "basis": basis,
    }
    for period in ("current", "prior"):
        values = {}
        absent = []
        for item in ITEM_ELEMENTS:
            key = (basis, period, item)
            if basis is not None and key in found:
                values[item] = found[key]
            else:
                values[item] = None
                absent.append(item)
        result[period] = values
        result["absent_items" if period == "current"
               else "prior_absent_items"] = absent
    return result


def _context_basis_period(context):
    """コンテキストIDから（連結・単体, 当期・前期）を返す。

    セグメント別（_...Member 接尾辞）は除く。ただし
    NonConsolidatedMember は単体の印として扱う。
    """
    base, _, suffix = context.partition("_")
    period = _CONTEXT_PERIODS.get(base)
    if period is None:
        return None, None
    if not suffix:
        return "consolidated", period
    if suffix == "NonConsolidatedMember":
        return "non_consolidated", period
    return None, None


def _parse_value(value):
    text = value.strip()
    if text in ("－", "-", ""):
        return None
    try:
        return int(text.replace(",", ""))
    except ValueError as e:
        raise ValueError("書類CSVの値が数値ではありません") from e


def extract_main_csv(zip_bytes):
    """type=5のZIPから本体CSVを取り出す純粋関数。

    本体はファイル名に -asr-（有報）／-ssr-（半期）を含むもの。
    無ければ最大のCSVを使う。
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as e:
        raise ValueError("書類の取得結果がZIPではありません") from e
    names = [name for name in archive.namelist()
             if name.lower().endswith(".csv")]
    if not names:
        raise ValueError("書類の取得結果にCSVが含まれていません")
    main = [name for name in names
            if "-asr-" in name or "-ssr-" in name]
    chosen = main[0] if main else max(
        names, key=lambda name: archive.getinfo(name).file_size)
    return archive.read(chosen)


def select_target_documents(documents):
    """インデックスの書類dict列から抽出対象を選ぶ純粋関数。

    同一期末では提出日時の新しい書類（訂正）を優先し、残りは
    fallback_documents に新しい順で並べる。訂正書類は一覧APIで
    対象期間が空のため、親書類から期間を引き継ぐ（実物確認済み）。
    親も期間も無い書類は除く。
    """
    by_id = {doc["doc_id"]: doc for doc in documents}
    annual = _select_groups(documents, _ANNUAL_TYPES, by_id)[:9]
    interim_groups = _select_groups(documents, _INTERIM_TYPES, by_id)
    latest_annual_end = (
        annual[0]["document"]["period_end"] if annual else None)
    interim = None
    for group in interim_groups:
        if latest_annual_end is None or \
                group["document"]["period_end"] > latest_annual_end:
            interim = group
            break
    return {"annual": annual, "interim": interim}


def _select_groups(documents, doc_types, by_id):
    groups = {}
    for doc in documents:
        if doc.get("doc_type_code") not in doc_types:
            continue
        if not doc.get("csv_flag"):
            continue
        if doc.get("withdrawal_status") not in (None, "", "0"):
            continue
        if doc.get("legal_status") == "0":
            continue
        doc = _with_inherited_period(doc, by_id)
        if doc.get("period_end") is None:
            continue
        groups.setdefault(doc["period_end"], []).append(doc)
    selected = []
    for period_end in sorted(groups, reverse=True):
        docs = sorted(
            groups[period_end],
            key=lambda d: (d.get("submit_datetime") is not None,
                           d.get("submit_datetime"), d["doc_id"]),
            reverse=True)
        selected.append({"document": docs[0],
                         "fallback_documents": docs[1:]})
    return selected


def _with_inherited_period(doc, by_id):
    if doc.get("period_end") is not None:
        return doc
    parent = by_id.get(doc.get("parent_doc_id"))
    seen = {doc["doc_id"]}
    while parent is not None and parent["doc_id"] not in seen:
        if parent.get("period_end") is not None:
            return {**doc,
                    "period_start": parent.get("period_start"),
                    "period_end": parent["period_end"]}
        seen.add(parent["doc_id"])
        parent = by_id.get(parent.get("parent_doc_id"))
    return doc


def ensure_financial_schema(conn):
    """解析用DBの財務系列テーブルを冪等に作成する。

    本体Alembicには入れない。既に揃っていれば何もしない
    （ポーリング中の参照でDDLのロックを取りに行かないため）。
    """
    existing = {
        row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public' AND table_name IN"
            " ('edinet_financial_series',"
            "  'edinet_financial_extractions',"
            "  'edinet_financial_jobs')").fetchall()
    }
    if len(existing) == 3:
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edinet_financial_series ("
        " stock_code text NOT NULL,"
        " period_kind text NOT NULL,"
        " period_start date,"
        " period_end date NOT NULL,"
        " basis text,"
        " values jsonb NOT NULL,"
        " absent_items jsonb NOT NULL,"
        " source_doc_id text,"
        " source_doc_description text,"
        " source_submit_datetime timestamptz,"
        " extracted_at timestamptz NOT NULL DEFAULT now(),"
        " PRIMARY KEY (stock_code, period_kind, period_end)"
        ")")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edinet_financial_extractions ("
        " stock_code text PRIMARY KEY,"
        " status text NOT NULL,"
        " reason text,"
        " source_doc_ids jsonb NOT NULL,"
        " extracted_at timestamptz NOT NULL DEFAULT now()"
        ")")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS edinet_financial_jobs ("
        " id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
        " stock_code text NOT NULL,"
        " status text NOT NULL,"
        " reason text,"
        " requested_at timestamptz NOT NULL DEFAULT now(),"
        " updated_at timestamptz NOT NULL DEFAULT now()"
        ")")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS"
        " edinet_financial_jobs_active_idx"
        " ON edinet_financial_jobs(stock_code)"
        " WHERE status IN ('pending', 'running')")


def _latest_job(conn, stock_code):
    row = conn.execute(
        f"SELECT {', '.join(_JOB_COLUMNS)} FROM edinet_financial_jobs"
        " WHERE stock_code = %s ORDER BY id DESC LIMIT 1",
        (stock_code,)).fetchone()
    return dict(row) if row else None


def request_extraction(conn, stock_code):
    """ジョブ表へ抽出依頼を入れる。実行中ならそれを返し重複を作らない。"""
    code = normalize_stock_code(stock_code)
    ensure_financial_schema(conn)
    job = _latest_job(conn, code)
    if job is not None and job["status"] in ("pending", "running"):
        return job
    if job is not None:
        row = conn.execute(
            "UPDATE edinet_financial_jobs SET status = 'pending',"
            " reason = NULL, requested_at = now(), updated_at = now()"
            f" WHERE id = %s RETURNING {', '.join(_JOB_COLUMNS)}",
            (job["id"],)).fetchone()
        return dict(row)
    try:
        with conn.transaction():
            row = conn.execute(
                "INSERT INTO edinet_financial_jobs(stock_code, status)"
                " VALUES (%s, 'pending')"
                f" RETURNING {', '.join(_JOB_COLUMNS)}",
                (code,)).fetchone()
    except psycopg.errors.UniqueViolation:
        return _latest_job(conn, code)
    return dict(row)


def _target_documents(conn, code):
    exists = conn.execute(
        "SELECT to_regclass('edinet_documents') AS name"
    ).fetchone()["name"]
    if exists is None:
        return select_target_documents([])
    documents = search_edinet_documents(
        conn, code, list(_ANNUAL_TYPES + _INTERIM_TYPES))
    return select_target_documents(documents)


def _selected_doc_ids(selected):
    entries = list(selected["annual"])
    if selected["interim"] is not None:
        entries.append(selected["interim"])
    ids = []
    for entry in entries:
        ids.append(entry["document"]["doc_id"])
        ids += [d["doc_id"] for d in entry["fallback_documents"]]
    return sorted(ids)


def get_cached_series(conn, stock_code):
    """キャッシュとインデックスの対象書類を突き合わせて返す。"""
    code = normalize_stock_code(stock_code)
    ensure_financial_schema(conn)
    selected = _target_documents(conn, code)
    target_ids = _selected_doc_ids(selected)
    extraction = conn.execute(
        "SELECT status, reason, source_doc_ids"
        " FROM edinet_financial_extractions WHERE stock_code = %s",
        (code,)).fetchone()
    rows = conn.execute(
        "SELECT period_kind, period_start, period_end, basis, values,"
        " absent_items, source_doc_id, source_doc_description,"
        " source_submit_datetime FROM edinet_financial_series"
        " WHERE stock_code = %s ORDER BY period_end",
        (code,)).fetchall()
    annual = [_period_dict(row) for row in rows
              if row["period_kind"] == "annual"][-10:]
    interim_rows = [_period_dict(row) for row in rows
                    if row["period_kind"] == "interim"]
    job = _latest_job(conn, code)
    status, reason = _cache_status(
        extraction, target_ids, bool(annual or interim_rows), job)
    return {
        "status": status,
        "reason": reason,
        "stock_code": code,
        "annual": annual,
        "interim": interim_rows[-1] if interim_rows else None,
        "job": job,
    }


def _period_dict(row):
    return {
        "period_start": row["period_start"],
        "period_end": row["period_end"],
        "basis": row["basis"],
        "values": row["values"],
        "absent_items": row["absent_items"],
        "source": {
            "doc_id": row["source_doc_id"],
            "doc_description": row["source_doc_description"],
            "submit_datetime": row["source_submit_datetime"],
        },
    }


def _cache_status(extraction, target_ids, has_cache, job):
    if extraction is not None and \
            sorted(extraction["source_doc_ids"]) == target_ids:
        return extraction["status"], extraction["reason"]
    if extraction is not None or has_cache:
        return "stale", "対象書類が更新されているため再抽出が必要です"
    if job is not None and job["status"] == "failed":
        return "failed", job["reason"]
    return "missing", None


async def process_pending_jobs(*, db=None, api_key=None,
                               interval_seconds=DEFAULT_INTERVAL_SECONDS,
                               sleep=None):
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
                conn, key, interval_seconds, sleep_fn)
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


async def _process_claimed_jobs(conn, key, interval_seconds, sleep_fn):
    processed = succeeded = failed = 0
    state = {"fetched": 0}
    async with httpx.AsyncClient(timeout=60) as client:
        while True:
            job = _claim_job(conn)
            if job is None:
                break
            processed += 1
            try:
                status, periods = await _extract_for_job(
                    conn, client, key, job, interval_seconds,
                    sleep_fn, state)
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


def _claim_job(conn):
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
                           sleep_fn, state):
    code = job["stock_code"]
    selected = _target_documents(conn, code)
    entries = list(selected["annual"])
    if selected["interim"] is not None:
        entries.append(selected["interim"])
    if not entries:
        reason = ("対象の開示書類（有価証券報告書・半期報告書）が"
                  "見つかりませんでした")
        _store_extraction(conn, code, "no_documents", reason, [], [])
        return "no_documents", 0
    parsed = {}
    for entry in entries:
        for doc in [entry["document"], *entry["fallback_documents"]]:
            if doc["doc_id"] not in parsed:
                parsed[doc["doc_id"]] = await _fetch_and_parse(
                    client, key, doc, interval_seconds, sleep_fn, state)
    latest = entries[0]
    if parsed[latest["document"]["doc_id"]][
            "accounting_standard"] == "ifrs":
        reason = ("IFRS適用企業のため、開示書類の財務系列は"
                  "未対応です（日本基準のみ対応）")
        _store_extraction(conn, code, "ifrs", reason,
                          _selected_doc_ids(selected), [])
        return "ifrs", 0
    annual = _build_annual_periods(selected["annual"], parsed)
    interim = None
    if selected["interim"] is not None:
        interim = _build_period(
            selected["interim"], parsed, "current")
    periods = [("annual", period) for period in annual]
    if interim is not None:
        periods.append(("interim", interim))
    _store_extraction(conn, code, "ok", None,
                      _selected_doc_ids(selected), periods)
    return "ok", len(periods)


async def _fetch_and_parse(client, key, doc, interval_seconds,
                           sleep_fn, state):
    if state["fetched"]:
        await sleep_fn(interval_seconds)
    state["fetched"] += 1
    try:
        response = await client.get(
            DOCUMENT_URL.format(doc_id=doc["doc_id"]),
            params={"type": "5", "Subscription-Key": key})
    except httpx.HTTPError as e:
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
    try:
        return parse_financial_csv(extract_main_csv(response.content))
    except ValueError as e:
        raise _JobFailure(f"{e}（書類 {doc['doc_id']}）") from e


def _json_error_status(response):
    try:
        status = (response.json().get("metadata") or {}).get("status")
    except Exception:
        return ""
    return f"（ステータス{status}）" if status else ""


def _merged_values(entry, parsed, period):
    """訂正書類に無い項目を親書類で補いながら1期間分を組み立てる。"""
    docs = [entry["document"], *entry["fallback_documents"]]
    values = {}
    absent = []
    for item in ITEM_ELEMENTS:
        for doc in docs:
            result = parsed[doc["doc_id"]]
            absent_key = ("absent_items" if period == "current"
                          else "prior_absent_items")
            if item not in result[absent_key]:
                values[item] = result[period][item]
                break
        else:
            values[item] = None
            absent.append(item)
    basis = next(
        (parsed[doc["doc_id"]]["basis"] for doc in docs
         if parsed[doc["doc_id"]]["basis"] is not None), None)
    return values, absent, basis


def _build_period(entry, parsed, period):
    doc = entry["document"]
    values, absent, basis = _merged_values(entry, parsed, period)
    if period == "current":
        start, end = doc.get("period_start"), doc["period_end"]
    else:
        end = doc["period_start"] - timedelta(days=1)
        start = end - (doc["period_end"] - doc["period_start"])
    return {
        "period_start": start,
        "period_end": end,
        "basis": basis,
        "values": values,
        "absent_items": absent,
        "source": {
            "doc_id": doc["doc_id"],
            "doc_description": doc.get("doc_description"),
            "submit_datetime": doc.get("submit_datetime"),
        },
    }


def _build_annual_periods(entries, parsed):
    """当期を前期より優先して最大10年分を古い順に組み立てる。"""
    contributions = {}
    # 前期（新しい書類の前期を優先）を先に入れ、当期で上書きする。
    for entry in entries:
        if entry["document"].get("period_start") is None:
            continue
        period = _build_period(entry, parsed, "prior")
        contributions.setdefault(period["period_end"], []).append(period)
    currents = {}
    for entry in entries:
        period = _build_period(entry, parsed, "current")
        currents[period["period_end"]] = period
    periods = []
    for period_end in sorted(set(contributions) | set(currents)):
        candidates = []
        if period_end in currents:
            candidates.append(currents[period_end])
        candidates += contributions.get(period_end, [])
        periods.append(_merge_periods(candidates))
    return periods[-10:]


def _merge_periods(candidates):
    """優先順の候補から項目ごとに最初の行ありの値を取る。"""
    merged = dict(candidates[0])
    values = {}
    absent = []
    for item in ITEM_ELEMENTS:
        for candidate in candidates:
            if item not in candidate["absent_items"]:
                values[item] = candidate["values"][item]
                break
        else:
            values[item] = None
            absent.append(item)
    merged["values"] = values
    merged["absent_items"] = absent
    if merged["basis"] is None:
        merged["basis"] = next(
            (c["basis"] for c in candidates if c["basis"]), None)
    return merged


def _store_extraction(conn, code, status, reason, doc_ids, periods):
    conn.execute(
        "DELETE FROM edinet_financial_series WHERE stock_code = %s",
        (code,))
    for kind, period in periods:
        conn.execute(
            "INSERT INTO edinet_financial_series"
            "(stock_code, period_kind, period_start, period_end, basis,"
            " values, absent_items, source_doc_id,"
            " source_doc_description, source_submit_datetime)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (code, kind, period["period_start"], period["period_end"],
             period["basis"], Jsonb(period["values"]),
             Jsonb(period["absent_items"]),
             period["source"]["doc_id"],
             period["source"]["doc_description"],
             period["source"]["submit_datetime"]))
    conn.execute(
        "INSERT INTO edinet_financial_extractions"
        "(stock_code, status, reason, source_doc_ids)"
        " VALUES (%s, %s, %s, %s)"
        " ON CONFLICT(stock_code) DO UPDATE SET"
        " status = EXCLUDED.status, reason = EXCLUDED.reason,"
        " source_doc_ids = EXCLUDED.source_doc_ids,"
        " extracted_at = now()",
        (code, status, reason, Jsonb(doc_ids)))

