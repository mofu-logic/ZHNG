"""データ取得結果（/data）の行組み立て（Issue #640）。

各種データ取得の記録（本体DBと解析用DB）から、項目ごとの
状態・最新データ・最終成功・件数・内容・次回予定を導く。
失敗そのものの記録が無い項目（EDINET書類一覧・J-Quants各項目）は、
毎日01:00の取得で進むはずの進捗が2日以上遅れていることを
失敗として見せる。本体DBの項目（蓄積データの反映、名証・福証・
札証日報、祝日カレンダー）も、直近記録が成功でも次回予定＋猶予を
過ぎて新しい成功が無ければ、鮮度切れとして失敗に見せる
（スケジューラやウォッチャーが止まると失敗記録自体が作られない
ため）。東証は手動ダウンロード前提のため鮮度判定の対象外とする。
記録が無い項目は正常と出さず「記録なし」とし、
解析用DBが読めない項目は「確認できません」とする。
"""
import logging
from datetime import datetime, time, timedelta

from app.analysis_db import analysis_db_conn
from app.config import JST
from app.core.ai_jgb_yield import read_cached_jgb_10y_yield
from app.fetch_scheduler import NIGHTLY_BATCH_START_TIME
from app.jquants_fins import DELAY_DAYS
from app.quotations.parse_common import MARKETS
from app.trading_calendar import _is_trading_day, _load_holidays

logger = logging.getLogger("stock-app")

# 毎日01:00の取得が1回分遅れるまでは正常として扱う遅れ（日数）。
# 01:00前は前日分までが最新のため、遅れ1日は通常の状態になる。
_STALE_LAG_DAYS = 2

_DAILY_NEXT = f"毎日{NIGHTLY_BATCH_START_TIME}"

# 鮮度判定の猶予。予定時刻を過ぎても実行中の可能性がある間は
# 失敗にしない。反映は開始時刻から6時間（バッチの実行と例外時の
# 30分後再試行を見込む）、相場表は取得開始9:00から3時間
# （12:00まで。クロール自体は数分程度で終わる）。
_APPLY_GRACE = timedelta(hours=6)
_QUOTATION_GRACE = timedelta(hours=3)
# 祝日カレンダーは最終成功から365日で再取得する。365日ちょうどは
# 更新予定日として猶予とし、超えたら鮮度切れとする。
_HOLIDAY_STALE_DAYS = 365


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


def _scheduled_start(now):
    """直近の開始予定時刻（01:00 JST固定の直近の発生）を返す。"""
    hour, minute = (
        int(part) for part in NIGHTLY_BATCH_START_TIME.split(":"))
    scheduled = datetime.combine(
        now.date(), time(hour, minute), tzinfo=JST)
    if scheduled > now:
        scheduled -= timedelta(days=1)
    return scheduled


def _apply_row(conn, now):
    """蓄積データの反映（夜間バッチ）の行。"""
    label = "蓄積データの反映"
    next_plan = _DAILY_NEXT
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
    scheduled = _scheduled_start(now)
    if (latest["finished_at"] < scheduled
            and now > scheduled + _APPLY_GRACE):
        return _row(
            label, "失敗", _fmt(snap_date), _fmt(last_success),
            f"未取得（再試行待ち）：{_fmt(scheduled)}開始分の"
            f"反映がありません・前回成功{latest['ok_count'] or 0:,}件",
            next_plan, failed=True,
        )
    return _row(
        label, "正常", _fmt(snap_date), _fmt(last_success),
        f"成功{latest['ok_count'] or 0:,}件", next_plan,
    )


def _holiday_row(conn, today):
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
    if (today - state["last_success_date"]).days > _HOLIDAY_STALE_DAYS:
        return _row(
            label, "失敗", _fmt(holidays["latest"]),
            _fmt(state["last_success_date"]),
            f"{holidays['count']:,}件・未取得（再試行待ち）："
            "最終成功から365日を超えています",
            next_plan, failed=True,
        )
    return _row(
        label, "正常", _fmt(holidays["latest"]),
        _fmt(state["last_success_date"]),
        f"{holidays['count']:,}件", next_plan,
    )


def _previous_trading_day(day, holidays):
    """day より前の直近の取引日を返す。"""
    day -= timedelta(days=1)
    while not _is_trading_day(day, holidays):
        day -= timedelta(days=1)
    return day


def _expected_quotation_snap_date(now, holidays):
    """取得できているはずの前取引日分の日付を返す。

    前取引日分は次の取引日の9:00以降に取得する。9:00＋猶予
    （12:00）を過ぎるまでは、その前取引日分はまだ取得できて
    いなくてよい。
    """
    today = now.date()
    crawl_deadline = datetime.combine(
        today, time(9, 0), tzinfo=JST) + _QUOTATION_GRACE
    if _is_trading_day(today, holidays) and now >= crawl_deadline:
        anchor = today
    else:
        anchor = _previous_trading_day(today, holidays)
    return _previous_trading_day(anchor, holidays)


def _quotation_rows(conn, now):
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
    success_max = {
        r["market"]: r for r in conn.execute(
            "SELECT market, max(snap_date) AS snap_date,"
            " max(created_at) AS created_at FROM quotation_imports"
            " WHERE status = 'success' GROUP BY market"
        ).fetchall()
    }
    expected_snap = _expected_quotation_snap_date(now, _load_holidays(conn))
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
        elif not manual and success_max[market]["snap_date"] < expected_snap:
            # 東証（手動ダウンロード）は鮮度判定の対象外
            rows.append(_row(
                label, "失敗", _fmt(success_max[market]["snap_date"]),
                _fmt(success_max[market]["created_at"]),
                f"未取得（再試行待ち）：{expected_snap:%Y/%m/%d}分",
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
    """国債金利情報は #638 のファイル保存キャッシュを参照する。

    キャッシュがあれば基準日・取得日時・10年利回りを正常表示し、
    無ければ記録なしとして出す（正常とは出さない）。表示のために
    取得には行かない。
    """
    label = "国債金利情報"
    next_plan = "次の営業日9:30頃"
    cached = read_cached_jgb_10y_yield()
    if cached is None:
        return _row(
            label, "記録なし", "―", "―",
            "キャッシュなし（AI相談時に取得して保存）", next_plan,
        )
    result, fetched_at = cached
    return _row(
        label, "正常", _fmt(result["reference_date"]),
        _fmt(fetched_at),
        f"10年利回り {result['yield_percent']:.3f}%", next_plan,
    )


def data_result_groups(conn, now):
    """区分ごとの行一覧を返す。conn は本体DB接続、now は現在時刻
    （JST。鮮度判定に使う）。"""
    today = now.date()
    analysis = _analysis_rows_or_unavailable(today)
    daily = [
        analysis["edinet_index"],
        analysis["jquants_fins"],
        analysis["jquants_master"],
        analysis["jquants_bars"],
        _apply_row(conn, now),
        _jgb_row(),
        _holiday_row(conn, today),
    ]
    return [
        ("毎日の取得・反映", daily),
        ("株式相場表", _quotation_rows(conn, now)),
        ("常時処理", [analysis["extraction"]]),
    ]
