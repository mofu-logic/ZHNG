"""株式相場表の取り込み実行（Issue #502）。

東証は自動取得しない。PC側スクリプトが scp した PDF を専用フォルダ
（volume マウント）で監視して取り込む。名証・福証・札証は日報PDFを
クロールするが、取得は1日1回程度に留める: 取引日の朝9時以降に
前取引日分を各市場1回だけ試行し、失敗した日付の再試行は次の取引日
以降に1日1回、設定した最大試行回数（tuning.toml の
quotations.max_crawl_attempts）までとする。土日祝日には自動取得しない
（Issue #610）。

テキスト化は pdftotext -layout（poppler-utils）で行う。MarkItDown
（pdf-converter）も検証したが、福証・札証で列・行の欠落があった
ため既存の抽出方法を採用した（parse.py 冒頭参照）。
"""
import asyncio
import hashlib
import logging
import os
import re
import subprocess
import time as time_module
from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx

from app.config import JST
from app.db import db as _default_db
from app.observability import emit_event
from app.quotations import parse as qparse
from app.quotations import store as qstore
from app.trading_calendar import _is_trading_day, _load_holidays
from app.config import HTTP_USER_AGENT
from app.tuning import TUNING

logger = logging.getLogger("stock-app")

CRAWL_MARKETS = ("名証", "福証", "札証")
CRAWL_START = time(9, 0)
# 値は tuning.toml が正（Issue #740）。
MAX_CRAWL_ATTEMPTS = TUNING.quotations.max_crawl_attempts
# 再試行候補として見る暦日数。前取引日を終点とする窓で、
# 休場が長くても前取引日分と直近の再試行待ちが窓から外れない
CRAWL_CANDIDATE_WINDOW_DAYS = 14
CONVERT_TIMEOUT_SECONDS = TUNING.quotations.convert_timeout_seconds
INBOX_ENV = "QUOTATION_INBOX_DIR"
DEFAULT_INBOX = "/srv/quotation-inbox"
_TSE_FILE_RE = re.compile(r"^stq_(\d{4})(\d{2})(\d{2})\.pdf$")
_TSE_CREATOR = b"Pentaho Reporting Engine"


def _default_convert(content):
    """pdftotext -layout でPDFバイト列をテキスト化する。"""
    result = subprocess.run(
        ["pdftotext", "-layout", "-", "-"],
        input=content, capture_output=True,
        timeout=CONVERT_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise RuntimeError(
            "相場表PDFをテキスト化できませんでした"
            f"（pdftotext 終了コード {result.returncode}）")
    return result.stdout.decode("utf-8", errors="replace")


def quotation_url(market, snap_date):
    """名証・福証・札証の日報PDFのURL。東証は自動取得しない。"""
    ymd = snap_date.strftime("%Y%m%d")
    if market == "名証":
        return (
            "https://www.nse.or.jp/market/condition/report/files/"
            f"{ymd}.pdf"
        )
    if market == "福証":
        return f"https://www.fse.or.jp/files/mar_day/{ymd}daily.pdf"
    if market == "札証":
        return (
            "https://www.sse.or.jp/files/dr/"
            f"{snap_date:%Y}/{snap_date:%m}/{ymd}_daily_report.pdf"
        )
    raise ValueError(f"自動取得しない市場です: {market}")


def _fetch_pdf(url):
    with httpx.Client(
        headers={"User-Agent": HTTP_USER_AGENT},
        timeout=TUNING.quotations.crawl_timeout_seconds,
        follow_redirects=True
    ) as client:
        response = client.get(url)
    if response.status_code != 200:
        raise RuntimeError(
            f"日報PDFを取得できませんでした（HTTP {response.status_code}）。"
            "次の取引日に自動で再試行します。")
    if b"%PDF-" not in response.content[:1024]:
        raise RuntimeError(
            "日報PDFを取得できませんでした（PDFではない応答）。"
            "次の取引日に自動で再試行します。")
    return response.content


def import_pdf_bytes(conn, market, pdf_bytes, *, source, expected_date,
                     convert=None):
    """PDFバイト列を取り込み、結果を記録して返す。例外は送出しない。

    同じ内容（ハッシュ一致）の成功済みファイルは skipped とし、
    記録も保存も繰り返さない（冪等）。
    """
    convert = convert or _default_convert
    file_hash = hashlib.sha256(pdf_bytes).hexdigest()
    if qstore.already_imported(conn, market, file_hash):
        return {"market": market, "snap_date": expected_date,
                "status": "skipped", "row_count": 0,
                "no_trade_count": 0, "error": None, "source": source}
    try:
        text = convert(pdf_bytes)
        snap_date, rows = qparse.parse_quotations(market, text)
        if expected_date is not None and snap_date != expected_date:
            raise ValueError(
                f"相場表の日付（{snap_date}）が想定日付"
                f"（{expected_date}）と一致しませんでした")
        counts = qstore.store_rows(conn, market, snap_date, rows)
        qstore.record_import(
            conn, market, snap_date, status="success",
            row_count=counts["row_count"],
            no_trade_count=counts["no_trade_count"], error=None,
            source=source, file_hash=file_hash)
        conn.commit()
    except Exception as e:
        conn.rollback()
        error = f"{type(e).__name__}: {e}"[:300]
        logger.exception("quotation import failed: %s %s", market, source)
        qstore.record_import(
            conn, market, expected_date, status="failed", row_count=0,
            no_trade_count=0, error=error, source=source,
            file_hash=file_hash)
        conn.commit()
        emit_event("quotation.failed", severity="WARNING", market=market,
                   snap_date=str(expected_date), source=source,
                   error=error)
        return {"market": market, "snap_date": expected_date,
                "status": "failed", "row_count": 0, "no_trade_count": 0,
                "error": error, "source": source}
    emit_event("quotation.imported", market=market,
               snap_date=str(snap_date), source=source,
               row_count=counts["row_count"],
               no_trade_count=counts["no_trade_count"])
    return {"market": market, "snap_date": snap_date, "status": "success",
            "row_count": counts["row_count"],
            "no_trade_count": counts["no_trade_count"], "error": None,
            "source": source}


def _record_tse_failure(db, snap_date, source, error):
    with db() as conn:
        qstore.record_import(
            conn, "東証", snap_date, status="failed", row_count=0,
            no_trade_count=0, error=error, source=source, file_hash=None)
        conn.commit()
    emit_event("quotation.failed", severity="WARNING", market="東証",
               snap_date=str(snap_date), source=source, error=error)
    return {"market": "東証", "snap_date": snap_date, "status": "failed",
            "row_count": 0, "no_trade_count": 0, "error": error,
            "source": source}


def scan_inbox(db, inbox_dir, *, convert=None, stable_seconds=10):
    """東証PDFの受け取りフォルダを1回走査して取り込む。

    対象は stq_YYYYMMDD.pdf 形式で作成ツールが Pentaho Reporting
    Engine のものだけ。転送途中のファイルを取り込まないよう、
    更新から stable_seconds 経っていないファイルは次回に回す。
    処理後は processed/（成功・取り込み済み）か failed/（失敗）へ
    移すので、受け取りフォルダが空になれば処理完了と分かる。
    """
    inbox = Path(inbox_dir)
    if not inbox.is_dir():
        return []
    results = []
    for path in sorted(inbox.glob("stq_*.pdf")):
        m = _TSE_FILE_RE.match(path.name)
        if not m:
            continue
        try:
            result = _scan_one(db, inbox, path, m, convert,
                               stable_seconds)
        except OSError:
            # 走査中に消えた・読めないファイルで他の処理を止めない
            logger.exception("quotation inbox file unreadable: %s",
                             path.name)
            continue
        if result is not None:
            results.append(result)
    return results


def _scan_one(db, inbox, path, m, convert, stable_seconds):
    if time_module.time() - path.stat().st_mtime < stable_seconds:
        return None
    try:
        expected = date(int(m.group(1)), int(m.group(2)),
                        int(m.group(3)))
    except ValueError:
        expected = None
    content = path.read_bytes()
    if expected is None:
        result = _record_tse_failure(
            db, None, path.name,
            "ファイル名の日付が正しくありませんでした。"
            "stq_YYYYMMDD.pdf の形式で送り直してください。")
    elif _TSE_CREATOR not in content:
        result = _record_tse_failure(
            db, expected, path.name,
            "東証の株式相場表PDFとして確認できませんでした"
            "（作成ツールが一致しません）。")
    else:
        with db() as conn:
            result = import_pdf_bytes(
                conn, "東証", content, source=path.name,
                expected_date=expected, convert=convert)
    dest_dir = inbox / (
        "processed" if result["status"] in ("success", "skipped")
        else "failed")
    dest_dir.mkdir(exist_ok=True)
    path.replace(dest_dir / path.name)
    return result


def _attempt_state(conn, market, snap_date):
    row = conn.execute(
        "SELECT COUNT(*) AS attempts,"
        " BOOL_OR(status = 'success') AS succeeded,"
        " MAX(created_at) AS last_at"
        " FROM quotation_imports WHERE market = %s AND snap_date = %s",
        (market, snap_date),
    ).fetchone()
    return row


def _due_targets(conn, now):
    """今日試行すべき (market, snap_date) の一覧。

    前取引日分が本命で、それ以前は失敗して再試行待ちの日付だけを
    対象にする（初回起動時に過去分をまとめて取りに行かない）。
    """
    holidays = _load_holidays(conn)
    today = now.date()
    if not _is_trading_day(today, holidays):
        return []  # 土日祝日（固定休業日を含む）は自動取得しない（#610）
    # 前取引日は休場の長さに依らず必ず候補にする。候補窓を
    # today 基準にすると、非取引日が長く続いたときに前取引日が
    # 窓の外に出て取得が落ちるため、窓は前取引日を終点とする
    # （#610レビュー）。未試行の日付を latest 以外対象にしない
    # 絞り込みは下で従来どおり行う
    day = today - timedelta(days=1)
    while not _is_trading_day(day, holidays):
        day -= timedelta(days=1)
    latest = day
    candidates = []
    while day >= latest - timedelta(
            days=CRAWL_CANDIDATE_WINDOW_DAYS - 1):
        if _is_trading_day(day, holidays):
            candidates.append(day)
        day -= timedelta(days=1)
    due = []
    for market in CRAWL_MARKETS:
        for snap_date in sorted(candidates):
            state = _attempt_state(conn, market, snap_date)
            if state["succeeded"]:
                continue
            if state["attempts"] >= MAX_CRAWL_ATTEMPTS:
                continue
            if snap_date != latest and state["attempts"] == 0:
                continue
            last_at = state["last_at"]
            if last_at is not None and \
                    last_at.astimezone(JST).date() >= today:
                continue  # 今日はもう試行した（1日1回）
            due.append((market, snap_date))
    return due


def crawl_due(db, now, *, fetch_pdf=None, convert=None):
    """名証・福証・札証の日報PDFを、期限が来た分だけ取得して取り込む。"""
    if now.time() < CRAWL_START:
        return []
    fetch_pdf = fetch_pdf or _fetch_pdf
    with db() as conn:
        due = _due_targets(conn, now)
    results = []
    for market, snap_date in due:
        url = quotation_url(market, snap_date)
        try:
            content = fetch_pdf(url)
        except Exception as e:
            with db() as conn:
                qstore.record_import(
                    conn, market, snap_date, status="failed", row_count=0,
                    no_trade_count=0, error=str(e)[:300], source=url,
                    file_hash=None)
                conn.commit()
            emit_event("quotation.failed", severity="WARNING",
                       market=market, snap_date=str(snap_date),
                       source=url, error=str(e)[:300])
            results.append({
                "market": market, "snap_date": snap_date,
                "status": "failed", "row_count": 0, "no_trade_count": 0,
                "error": str(e)[:300], "source": url})
            continue
        with db() as conn:
            results.append(import_pdf_bytes(
                conn, market, content, source=url,
                expected_date=snap_date, convert=convert))
    return results


async def quotation_watcher(*, db=_default_db, inbox_dir=None,
                            poll_seconds=15, now_fn=None):
    """フォルダ監視と他市場クロールを回す常駐ループ。

    変換・取得は数十秒かかりうるため、イベントループを塞がないよう
    スレッドで実行する。1回の失敗でループを止めない。
    """
    inbox = inbox_dir or os.environ.get(INBOX_ENV, DEFAULT_INBOX)
    now_fn = now_fn or (lambda: datetime.now(JST))
    while True:
        try:
            await asyncio.to_thread(scan_inbox, db, inbox)
            await asyncio.to_thread(crawl_due, db, now_fn())
        except Exception:
            logger.exception("quotation watcher iteration failed")
        await asyncio.sleep(poll_seconds)
