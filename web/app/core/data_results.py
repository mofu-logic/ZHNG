"""データ取得結果（/data）の行組み立て（Issue #640）。

各種データ取得の記録（本体DBと解析用DB）から、項目ごとの
状態・最新データ・最終成功・件数・内容・次回予定を導く。
失敗そのものの記録が無い項目（EDINET書類一覧・J-Quants各項目）は、
毎日01:00の取得で進むはずの進捗が2日以上遅れていることを
失敗として見せる。記録が無い項目は正常と出さず「記録なし」とし、
解析用DBが読めない項目は「確認できません」とする。
"""
import logging
from datetime import datetime, timedelta

from app.analysis_db import analysis_db_conn
from app.config import JST
from app.jquants_fins import DELAY_DAYS
from app.quotations.parse_common import MARKETS

logger = logging.getLogger("stock-app")

# 毎日01:00の取得が1回分遅れるまでは正常として扱う遅れ（日数）。
# 01:00前は前日分までが最新のため、遅れ1日は通常の状態になる。
_STALE_LAG_DAYS = 2

_DAILY_NEXT = "毎日01:00"


def _fmt(value):
    """日付・日時を表示用に整える。記録が無ければ「―」。"""
    if value is None:
        return "―"
    if isinstance(value, datetime):
        return value.astimezone(JST).strftime("%Y/%m/%d %H:%M")
    return value.strftime("%Y/%m/%d")


def _row(label, status, latest, last_success, content, next_plan,
         failed=False):
    return dict(
        label=label, status=status, latest=latest,
        last_success=last_success, content=content,
        next_plan=next_plan, failed=failed,
    )


def _no_record(label, next_plan):
    return _row(label, "記録なし", "―", "―", "―", next_plan)


def _unavailable(label, next_plan):
    return _row(
        label, "確認できません", "―", "―",
        "解析用DBに接続できませんでした", next_plan, failed=True,
    )


def _daily_progress_row(label, latest, updated_at, count, expected,
                        backfill_remaining=0, delay_note=""):
    """毎日01:00に進む進捗項目（EDINET・J-Quants）の行。"""
    if latest is None:
        return _no_record(label, _DAILY_NEXT)
    latest_text = _fmt(latest) + delay_note
    if (expected - latest).days >= _STALE_LAG_DAYS:
        return _row(
            label, "失敗", latest_text, _fmt(updated_at),
            f"未取得（再試行待ち）・蓄積{count:,}件",
            _DAILY_NEXT, failed=True,
        )
    if backfill_remaining > 0:
        return _row(
            label, "取得中", latest_text, _fmt(updated_at),
            f"{count:,}件・初回埋め中（残り{backfill_remaining:,}日分）",
            _DAILY_NEXT,
        )
    return _row(
        label, "正常", latest_text, _fmt(updated_at),
        f"{count:,}件", _DAILY_NEXT,
    )


def _remaining(backfill_next, backfill_from):
    if backfill_next is None:
        return 0
    return max(0, (backfill_next - backfill_from).days + 1)


def _analysis_rows(conn, today):
    """解析用DBの記録から行を作る。項目名をキーにした dict。"""
    boundary = today - timedelta(days=DELAY_DAYS)
    delay_note = "（12週間遅延）"
    rows = {}

    edinet = conn.execute(
        "SELECT p.last_fetched_date AS latest, p.updated_at,"
        " (SELECT count(*) FROM edinet_documents) AS count"
        " FROM edinet_index_progress p WHERE p.id = 1"
    ).fetchone()
    rows["edinet_index"] = _daily_progress_row(
        "EDINET書類一覧",
        edinet["latest"] if edinet else None,
        edinet["updated_at"] if edinet else None,
        edinet["count"] if edinet else 0,
        today,
    )

    fins = conn.execute(
        "SELECT p.latest_fetched_date AS latest, p.updated_at,"
        " p.backfill_next_date, p.backfill_from_date,"
        " (SELECT count(*) FROM jquants_fins_summary) AS count"
        " FROM jquants_fetch_progress p WHERE p.id = 1"
    ).fetchone()
    rows["jquants_fins"] = _daily_progress_row(
        "J-Quants財務サマリー",
        fins["latest"] if fins else None,
        fins["updated_at"] if fins else None,
        fins["count"] if fins else 0,
        boundary,
        backfill_remaining=_remaining(
            fins["backfill_next_date"], fins["backfill_from_date"]
        ) if fins else 0,
        delay_note=delay_note,
    )

    master = conn.execute(
        "SELECT max(as_of_date) AS latest, max(fetched_at) AS updated_at,"
        " count(*) AS count FROM jquants_equities_master"
    ).fetchone()
    rows["jquants_master"] = _daily_progress_row(
        "J-Quants銘柄マスタ", master["latest"], master["updated_at"],
        master["count"], boundary, delay_note=delay_note,
    )

    bars = conn.execute(
        "SELECT p.latest_fetched_date AS latest, p.updated_at,"
        " p.backfill_next_date, p.backfill_from_date,"
        " (SELECT count(*) FROM jquants_daily_bars) AS count"
        " FROM jquants_daily_bars_progress p WHERE p.id = 1"
    ).fetchone()
    rows["jquants_bars"] = _daily_progress_row(
        "J-Quants日足",
        bars["latest"] if bars else None,
        bars["updated_at"] if bars else None,
        bars["count"] if bars else 0,
        boundary,
        backfill_remaining=_remaining(
            bars["backfill_next_date"], bars["backfill_from_date"]
        ) if bars else 0,
        delay_note=delay_note,
    )

    rows["extraction"] = _extraction_row(conn)
    return rows


def _extraction_row(conn):
    label = "EDINET財務系列の抽出"
    next_plan = "常時処理"
    jobs = conn.execute(
        "SELECT"
        " count(*) FILTER (WHERE status = 'done') AS done,"
        " count(*) FILTER (WHERE status = 'failed') AS failed,"
        " count(*) FILTER (WHERE status IN ('pending', 'running'))"
        "   AS waiting,"
        " max(updated_at) FILTER (WHERE status = 'done') AS last_done"
        " FROM edinet_financial_jobs"
    ).fetchone()
    extractions = conn.execute(
        "SELECT count(*) AS count,"
        " greatest(max(extracted_at), %s) AS last_success"
        " FROM edinet_financial_extractions",
        (jobs["last_done"],),
    ).fetchone()
    last_success = extractions["last_success"]
    if jobs["failed"]:
        return _row(
            label, "失敗", _fmt(last_success), _fmt(last_success),
            f"失敗{jobs['failed']:,}件・処理待ち{jobs['waiting']:,}件"
            f"・完了{jobs['done']:,}件",
            next_plan, failed=True,
        )
    if jobs["waiting"]:
        return _row(
            label, "処理待ち", _fmt(last_success), _fmt(last_success),
            f"処理待ち{jobs['waiting']:,}件・完了{jobs['done']:,}件",
            next_plan,
        )
    if max(extractions["count"], jobs["done"]):
        count = max(extractions["count"], jobs["done"])
        return _row(
            label, "正常", _fmt(last_success), _fmt(last_success),
            f"{count:,}件", next_plan,
        )
    return _no_record(label, next_plan)


_ANALYSIS_LABELS = (
    ("edinet_index", "EDINET書類一覧"),
    ("jquants_fins", "J-Quants財務サマリー"),
    ("jquants_master", "J-Quants銘柄マスタ"),
    ("jquants_bars", "J-Quants日足"),
    ("extraction", "EDINET財務系列の抽出"),
)


def _analysis_rows_or_unavailable(today):
    """解析用DBが読めなくても画面を出すため、失敗時は全項目を
    「確認できません」にする。"""
    try:
        with analysis_db_conn() as conn:
            return _analysis_rows(conn, today)
    except Exception:
        logger.exception("data results: analysis DB unavailable")
        return {
            key: _unavailable(
                label, "常時処理" if key == "extraction" else _DAILY_NEXT)
            for key, label in _ANALYSIS_LABELS
        }


def _apply_row(conn, fetch_start_time):
    """蓄積データの反映（夜間バッチ）の行。"""
    label = "蓄積データの反映"
    next_plan = f"毎日{fetch_start_time}"
    latest = conn.execute(
        "SELECT coalesce(ok_count, 0) AS ok_count, ng_count, finished_at" " FROM fetch_runs"
        " WHERE note LIKE 'batch%' AND finished_at IS NOT NULL"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if latest is None:
        return _no_record(label, next_plan)
    last_success = conn.execute(
        "SELECT max(finished_at) AS finished_at FROM fetch_runs"
        " WHERE note LIKE 'batch%' AND finished_at IS NOT NULL"
        " AND coalesce(ng_count, 0) = 0"
    ).fetchone()["finished_at"]
    snap_date = conn.execute(
        "SELECT max(snap_date) AS snap_date FROM daily_snapshots"
    ).fetchone()["snap_date"]
    if latest["ng_count"]:
        return _row(
            label, "失敗", _fmt(snap_date), _fmt(last_success),
            f"成功{latest['ok_count'] or 0:,}件"
            f"・失敗{latest['ng_count']:,}件（未反映）",
            next_plan, failed=True,
        )
    return _row(
        label, "正常", _fmt(snap_date), _fmt(last_success),
        f"成功{latest['ok_count'] or 0:,}件", next_plan,
    )


def _holiday_row(conn):
    label = "祝日カレンダー"
    next_plan = "年1回（最終成功から365日後）"
    state = conn.execute(
        "SELECT last_success_date, refresh_failed"
        " FROM trading_calendar_state"
        " WHERE id = 1 AND last_success_date IS NOT NULL"
    ).fetchone()
    if state is None:
        return _no_record(label, next_plan)
    holidays = conn.execute(
        "SELECT count(*) AS count, max(holiday_date) AS latest"
        " FROM trading_holidays"
    ).fetchone()
    if state["refresh_failed"]:
        return _row(
            label, "失敗", _fmt(holidays["latest"]),
            _fmt(state["last_success_date"]),
            f"{holidays['count']:,}件・更新できていません（再試行待ち）",
            next_plan, failed=True,
        )
    return _row(
        label, "正常", _fmt(holidays["latest"]),
        _fmt(state["last_success_date"]),
        f"{holidays['count']:,}件", next_plan,
    )


def _quotation_rows(conn):
    """株式相場表の市場ごとの行（MARKETS 順）。"""
    latest = {
        r["market"]: r for r in conn.execute(
            "SELECT DISTINCT ON (market) market, snap_date, status,"
            " coalesce(row_count, 0) AS row_count,"
            " coalesce(nullif(error, ''),"
            " '取り込めませんでした') AS error,"
            " created_at FROM quotation_imports"
            " ORDER BY market, id DESC"
        ).fetchall()
    }
    last_success = {
        r["market"]: r for r in conn.execute(
            "SELECT DISTINCT ON (market) market, snap_date, row_count,"
            " created_at FROM quotation_imports WHERE status = 'success'"
            " ORDER BY market, id DESC"
        ).fetchall()
    }
    rows = []
    for market in MARKETS:
        manual = market == "東証"
        label = "東証（手動ダウンロード）" if manual else f"{market}日報"
        next_plan = (
            "手動ダウンロード待ち" if manual
            else "次の取引日9:00以降"
        )
        current = latest.get(market)
        if current is None:
            rows.append(_no_record(label, next_plan))
            continue
        success = last_success.get(market) or {}
        if current["status"] == "failed":
            detail = current["error"]
            rows.append(_row(
                label, "失敗", _fmt(success.get("snap_date")),
                _fmt(success.get("created_at")),
                f"未取得（再試行待ち）：{detail}",
                next_plan, failed=True,
            ))
        else:
            rows.append(_row(
                label, "正常", _fmt(current["snap_date"]),
                _fmt(current["created_at"]),
                f"{current['row_count'] or 0:,}件", next_plan,
            ))
    return rows


def _jgb_row():
    """国債金利情報は蓄積記録が無く、AI相談時に都度取得するだけ
    なので、記録なしとして出す（正常とは出さない）。"""
    return _row(
        "国債金利情報", "記録なし", "―", "―",
        "蓄積記録なし（AI相談時に都度取得）", "都度取得",
    )


def data_result_groups(conn, fetch_start_time, today):
    """区分ごとの行一覧を返す。conn は本体DB接続。"""
    analysis = _analysis_rows_or_unavailable(today)
    daily = [
        analysis["edinet_index"],
        analysis["jquants_fins"],
        analysis["jquants_master"],
        analysis["jquants_bars"],
        _apply_row(conn, fetch_start_time),
        _jgb_row(),
        _holiday_row(conn),
    ]
    return [
        ("毎日の取得・反映", daily),
        ("株式相場表", _quotation_rows(conn)),
        ("常時処理", [analysis["extraction"]]),
    ]
