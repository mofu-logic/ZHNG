"""AI相談の文脈の固定組み立て（Issue #75 第2段）。

銘柄の基本情報・現在値と前日比・保有状況・配当優待の事実・
既存の判断・直近の売買履歴を、相談レコードの控えとして保存する
文に組み立てる。過去の相談は含めない。
"""
import time
from concurrent.futures import ThreadPoolExecutor

from app.core.ai_context_indicators import build_indicator_section
from app.core.current_indicators import fetch_indicators
from app.core.dividend_forecast import latest_dividend
from app.core.yield_change import (
    benefit_yield,
    dividend_yield_pct,
    price_change,
)
from app.core.ai_context_series_indicators import TRADING_DAYS
from app.core.ai_edinet_documents import fetch_document_index
from app.core.ai_edinet_financials import fetch_financial_series
from app.core.ai_jgb_yield import fetch_latest_jgb_10y_yield
from app.core.ai_jquants_forecast import fetch_latest_forecast
from app.formatting import fnum, fmt_price
from app.observability import emit_event
from app.timezones import JST
from app.tuning import TUNING


# ---------------------------------------------------------------- 文脈

def _as_of_text(value):
    """現在値の時点。取れない場合はその旨を明示する。"""
    if value is None:
        return "不明（取得日時が取れていません）"
    if getattr(value, "tzinfo", None) is not None:
        value = value.astimezone(JST)
    if hasattr(value, "hour"):
        return value.isoformat(sep=" ", timespec="seconds")
    return value.isoformat()


def _latest_price(conn, code):
    """現在値の事実（値・時点・出所）と前日終値を返す。

    現在値の正は current_prices（daily_snapshots の直近の終値、
    時点はその日の15:30 JST）1つ。前日終値は直近スナップ
    ショットの prev_close。文脈の現在値表示と計算済み指標の
    入力で共用し、どちらも同じ現在値を見る。取れない場合は
    現在値を None とする（#472）。
    """
    row = conn.execute(
        "SELECT price, captured_at FROM current_prices WHERE code = %s",
        (code,),
    ).fetchone()
    snap = conn.execute(
        "SELECT prev_close FROM daily_snapshots"
        " WHERE code = %s ORDER BY snap_date DESC LIMIT 1", (code,),
    ).fetchone()
    prev = fnum(snap["prev_close"]) if snap is not None else None
    value = fnum(row["price"]) if row else None
    if value is None:
        return None, prev
    captured_at = row["captured_at"]
    if getattr(captured_at, "tzinfo", None) is not None:
        captured_at = captured_at.astimezone(JST)
    return ({"value": value, "as_of": captured_at,
             "source": "現在値（株式相場表の終値）"}, prev)


def _price_lines(conn, code):
    latest, prev = _latest_price(conn, code)
    price = latest["value"] if latest is not None else None
    lines = []
    if price is not None:
        lines.append(
            f"現在値: {fmt_price(price)}円"
            f"（時点（取得日時）: {_as_of_text(latest['as_of'])}）")
    if prev is not None:
        lines.append(f"前日終値: {fmt_price(prev)}円")
        change, change_pct = price_change(price, prev)
        if change is not None:
            lines.append(
                f"前日比: {fmt_price(change)}円"
                f"（{change_pct:.2f}%）")
    return lines, price


def _holding_lines(conn, code, price):
    rows = conn.execute(
        "SELECT * FROM holdings WHERE code = %s"
        " ORDER BY account_type, broker", (code,),
    ).fetchall()
    if not rows:
        return ["保有なし（この銘柄は保有していません）"]
    lines = []
    for r in rows:
        avg = fnum(r["avg_price"]) or 0.0
        shares = r["shares"]
        parts = [
            f"口座区分: {r['account_type']}",
            f"証券会社: {r['broker'] or '―'}",
            f"株数: {shares:,}株",
            f"平均取得単価: {fmt_price(avg)}円",
        ]
        if price is not None:
            parts.append(f"評価額: {fmt_price(price * shares)}円")
            parts.append(f"損益: {fmt_price((price - avg) * shares)}円")
        lines.append("- " + "、".join(parts))
    total_shares = sum(r["shares"] for r in rows)
    total = [f"合計: 株数: {total_shares:,}株"]
    if price is not None:
        total.append(f"評価額: {fmt_price(price * total_shares)}円")
        total.append(
            "損益: " + fmt_price(sum(
                (price - (fnum(r["avg_price"]) or 0.0)) * r["shares"]
                for r in rows)) + "円")
    lines.append("- " + "、".join(total))
    return lines


def _benefit_lines(conn, code, price=None):
    """配当・優待の事実。配当は最新開示の配当予想（入口）から、
    優待は手入力の benefits から引く（Issue #577）。
    """
    row = conn.execute(
        "SELECT benefit_value, benefit_desc, benefit_status"
        " FROM benefits WHERE code = %s",
        (code,),
    ).fetchone()
    selected = latest_dividend(conn, code)
    if row is None and selected is None:
        return ["配当・優待の情報は未登録"]
    dividend = selected["value"] if selected is not None else None
    benefit_value = fnum(row["benefit_value"]) if row else None
    lines = []
    if dividend is not None:
        disc = selected.get("disc_date") if selected else None
        disc_text = (f"開示日: {disc.isoformat()}、"
                     if disc is not None else "開示日は未記録、")
        lines.append(
            f"1株配当（会社予想）: {fmt_price(dividend)}円"
            f"（出典: J-Quants、{disc_text}無料枠は12週間遅延）")
        div_yield = dividend_yield_pct(dividend, price)
        if div_yield is not None:
            lines.append(
                f"配当利回り: {div_yield:.2f}%"
                "（会社予想配当で計算）")
    # 優待込み利回りは共通式（Issue #586）に合わせ、配当が
    # 無い優待のみの銘柄でも配当0として現在値があれば出す。
    # 配当も優待も無い銘柄では行を出さない。
    total_shares = conn.execute(
        "SELECT COALESCE(SUM(shares), 0) AS n FROM holdings"
        " WHERE code = %s", (code,),
    ).fetchone()["n"]
    yb = benefit_yield(dividend, benefit_value, price, total_shares)
    if yb is not None:
        lines.append(f"優待込み利回り: {yb * 100:.2f}%")
    if row is not None and row["benefit_value"] is not None:
        lines.append(f"優待体感額: {fmt_price(row['benefit_value'])}円")
    if row is not None and row["benefit_status"]:
        lines.append(f"優待の状態: {row['benefit_status']}")
    if row is not None and row["benefit_desc"]:
        lines.append(f"優待の内容: {row['benefit_desc']}")
    return lines or ["配当・優待の情報は未登録"]


def _judgment_lines(conn, code):
    lines = []
    j = conn.execute(
        "SELECT * FROM stock_judgments WHERE code = %s", (code,),
    ).fetchone()
    # 方針は銘柄に対して1つ（Issue #582）。保有・候補の判断とは
    # 分けて1回だけ出す。
    if j is not None and j["policy"]:
        lines.append(f"方針={j['policy']}")
    # 保有の判断は、保有側の事実があるときだけ出す。候補の
    # メモ等で判断行が作られただけでは出さない（#624）。
    if j is not None and (j["judgment_note"] or j["funding_target"]
                          or j["judgment_on"]):
        lines.append(
            f"保有の判断: 判断メモ={j['judgment_note'] or '―'}、"
            f"売却候補={'はい' if j['funding_target'] else 'いいえ'}")
    c = conn.execute(
        "SELECT * FROM candidates WHERE code = %s", (code,),
    ).fetchone()
    if c is not None:
        # メモ・希望購入価格は銘柄の判断（#624）、優先度は候補側。
        lines.append(
            f"購入候補の判断: メモ={(j['memo'] if j else None) or '―'}、"
            f"希望購入価格="
            f"{fmt_price(j['target_price'] if j else None)}円、"
            f"優先度={c['priority'] or '―'}")
    return lines or ["既存の判断は未登録"]


def _trade_lines(conn, code):
    lines = []
    buys = conn.execute(
        "SELECT * FROM buy_lots WHERE code = %s"
        " ORDER BY COALESCE(executed_date, order_start_date) DESC NULLS LAST,"
        " id DESC LIMIT 5", (code,),
    ).fetchall()
    for r in buys:
        day = r["executed_date"] or r["order_start_date"]
        lines.append(
            f"買い: {day}、状態={r['status']}、"
            f"口座={r['account_type'] or '―'}、"
            f"株数={r['executed_shares'] if r['executed_shares'] is not None else r['shares']}株、"
            f"単価={fmt_price(r['avg_price'])}円")
    sales = conn.execute(
        "SELECT * FROM sales WHERE code = %s"
        " ORDER BY COALESCE(executed_date, order_start_date) DESC NULLS LAST,"
        " id DESC LIMIT 5", (code,),
    ).fetchall()
    for r in sales:
        day = r["executed_date"] or r["order_start_date"]
        lines.append(
            f"売り: {day}、状態={r['status']}、"
            f"口座={r['account_type'] or '―'}、"
            f"株数={r['executed_shares'] if r['executed_shares'] is not None else r['sell_shares']}株、"
            f"売り単価={fmt_price(r['sell_price'])}円、"
            f"損益={fmt_price(r['profit'])}円")
    return lines or ["直近の売買履歴はありません"]


def build_context(conn, code):
    """文脈を固定組み立てで作る。過去の相談は含めない。"""
    stock = conn.execute(
        "SELECT * FROM stocks WHERE code = %s", (code,),
    ).fetchone()
    name = stock["name"] if stock else code
    market = stock["market"] if stock else "―"
    price_lines, price = _price_lines(conn, code)
    sections = [
        "## 基本情報\n"
        f"銘柄名: {name}\n銘柄コード: {code}\n市場: {market}",
        "## 現在値と前日比\n" + "\n".join(price_lines or ["現在値は未取得"]),
        "## 保有状況\n" + "\n".join(_holding_lines(conn, code, price)),
        "## 配当・優待の事実\n" + "\n".join(
            _benefit_lines(conn, code, price)),
        "## 既存の判断\n" + "\n".join(_judgment_lines(conn, code)),
        "## 直近の売買履歴\n" + "\n".join(_trade_lines(conn, code)),
    ]
    return "\n\n".join(sections)


def collect_indicator_inputs(conn, code):
    """計算済み指標の入力をDBの事実から集める。

    現在値・1株配当とも文脈表示と共用の選択（_latest_price／
    最新開示の配当予想の入口）で集め、時点と出所を付ける。無いものは
    None（#472）。trading_days は株式相場表の日次データで
    終値・出来高のそろう直近20営業日分を古い順に返し、無ければ
    空list（#535）。saved_indicators は読み口 current_indicators
    の保存指標（PBR・自己資本比率・時価総額・ROEと各開示日）で、
    行が無ければ None（#584）。
    """
    return {"price": _latest_price(conn, code)[0],
            "dividend": _collect_dividend(conn, code),
            "trading_days": _collect_trading_days(conn, code),
            "saved_indicators": _collect_saved_indicators(conn, code)}


_SAVED_INDICATOR_KEYS = (
    "pbr", "pbr_disc_date", "equity_ratio", "equity_ratio_disc_date",
    "market_cap_m", "market_cap_disc_date", "roe", "roe_disc_date")


def _collect_saved_indicators(conn, code):
    """保存指標を読み口 current_indicators から集める（#584）。

    項目ごとに値のある直近行の値と開示日が返るため、相場表
    取り込み直後の空欄行でも消えない。行が無ければ None、行が
    あれば各項目 None を含む dict を返す。
    """
    row = fetch_indicators(conn, code)
    if row is None:
        return None
    return {key: row[key] for key in _SAVED_INDICATOR_KEYS}


def _collect_trading_days(conn, code):
    rows = conn.execute(
        "SELECT snap_date, close_price, volume FROM daily_snapshots"
        " WHERE code = %s AND close_price IS NOT NULL"
        " AND volume IS NOT NULL"
        " ORDER BY snap_date DESC LIMIT %s", (code, TRADING_DAYS),
    ).fetchall()
    return [{"snap_date": row["snap_date"],
             "close_price": row["close_price"],
             "volume": row["volume"]}
            for row in reversed(rows)]


def _collect_dividend(conn, code):
    return latest_dividend(conn, code)


def stock_exists(conn, code):
    return conn.execute(
        "SELECT 1 FROM stocks WHERE code = %s"
        " UNION ALL SELECT 1 FROM holdings WHERE code = %s"
        " UNION ALL SELECT 1 FROM candidates WHERE code = %s"
        " UNION ALL SELECT 1 FROM benefits WHERE code = %s"
        " LIMIT 1", (code, code, code, code),
    ).fetchone() is not None


# ------------------------------------------------- 文脈への数値追加

# 相談開始時に決定論的に取れる数値（日本国債10年利回り・EDINET
# 財務系列・J-Quants最新予想）を文脈へ足す（Issue #472、#487）。
# 取得は並行に行い、1件
# あたり上限時間を設ける。失敗・時間切れ・準備中などは不足として
# 明示し、片方の失敗でもう片方を捨てず、相談自体は落とさない。
# 数値の内容はログに出さず、失敗の理由だけを記録する。

_MISSING_NOTE = "この情報は不足として明示し、推測で補わないでください。"
_JGB_LABEL = "日本国債10年利回り"
_JGB_SOURCE = "jgb_10y_yield"
_EDINET_LABEL = "開示書類の財務系列"
_EDINET_SOURCE = "edinet_financial_series"
_JQUANTS_LABEL = "業績予想（J-Quants）"
_JQUANTS_SOURCE = "jquants_forecast"
_INDICATORS_LABEL = "計算済み指標"
_INDICATORS_SOURCE = "ai_context_indicators"
_DOCUMENT_INDEX_LABEL = "蓄積書類索引"
_DOCUMENT_INDEX_SOURCE = "edinet_document_index"


def _log_fetch_failure(source, code, reason):
    emit_event("ai_context.context_values_failed", severity="ERROR",
               source=source, code=code, reason=reason)


def _missing_section(label, reason):
    return (f"## {label}\n"
            f"{label}を取得できませんでした。理由: {reason}。"
            f"{_MISSING_NOTE}")


def _error_reason(error):
    return f"{error.__class__.__name__}: {error}"


def _failure_reason(error, timeout_seconds):
    if isinstance(error, TimeoutError):
        return f"取得が上限時間（{timeout_seconds}秒）を超えました"
    return _error_reason(error)


def _failed_section(label, source, code, error, timeout_seconds):
    reason = _failure_reason(error, timeout_seconds)
    _log_fetch_failure(source, code, reason)
    return _missing_section(label, reason)


def _jgb_section(result, error, code, timeout_seconds):
    if error is not None:
        return _failed_section(_JGB_LABEL, _JGB_SOURCE, code, error,
                               timeout_seconds)
    return (
        f"## {_JGB_LABEL}\n"
        f"{_JGB_LABEL}: {result['yield_percent']:.3f}%"
        f"（基準日: {result['reference_date'].isoformat()}、"
        f"出典: 財務省「国債金利情報」 {result['source_url']}）")


def _edinet_section(result, error, code, timeout_seconds):
    if error is not None:
        return _failed_section(_EDINET_LABEL, _EDINET_SOURCE, code,
                               error, timeout_seconds)
    if result["status"] in ("unavailable", "failed", "invalid"):
        _log_fetch_failure(_EDINET_SOURCE, code,
                           result.get("reason") or result["status"])
    return f"## {_EDINET_LABEL}\n" + result["text"]


def _document_index_section(result, error, code, timeout_seconds):
    if error is not None:
        return _failed_section(_DOCUMENT_INDEX_LABEL,
                               _DOCUMENT_INDEX_SOURCE, code, error,
                               timeout_seconds)
    if result["status"] in ("unavailable", "invalid"):
        _log_fetch_failure(_DOCUMENT_INDEX_SOURCE, code,
                           result.get("reason") or result["status"])
    return f"## {_DOCUMENT_INDEX_LABEL}\n" + result["text"]


def _jquants_section(result, error, code, timeout_seconds):
    if error is not None:
        return _failed_section(_JQUANTS_LABEL, _JQUANTS_SOURCE, code,
                               error, timeout_seconds)
    # 未蓄積・未設定は通常起こり得る状態のため、不足は文脈に
    # 明示するだけとし、エラーとしては記録しない（取得側の
    # 失敗は analysis-index のログに理由付きで残る）。
    return f"## {_JQUANTS_LABEL}\n" + result["text"]


def _safe_section(label, source, code, build):
    """組み立て自体の失敗でも相談を落とさず、不足として明示する。"""
    try:
        return build()
    except Exception as e:
        reason = _error_reason(e)
        _log_fetch_failure(source, code, reason)
        return _missing_section(label, reason)


def _indicator_section(edinet_result, indicator_inputs,
                       jquants_result=None, jquants_error=None,
                       timeout_seconds=TUNING.ai_context.fetch_timeout_seconds):
    """構造化データと入力から計算済み指標の節を作る。

    EDINETが取れなくても、現在値と配当だけで作れる指標は計算し、
    残りは不足として明示する（#472）。J-Quants予想が取れない
    場合は理由を渡し、予想指標を不足として明示する（#489）。
    """
    series = (edinet_result or {}).get("series") or {}
    inputs = indicator_inputs or {}
    forecast = (jquants_result or {}).get("forecast")
    if forecast is not None:
        reason = None
    elif jquants_error is not None:
        reason = _failure_reason(jquants_error, timeout_seconds)
    else:
        reason = (jquants_result or {}).get("reason") or \
            "業績予想の構造化データがありません"
    return build_indicator_section(
        inputs.get("price"), inputs.get("dividend"),
        series.get("annual"), forecast=forecast,
        forecast_reason=reason,
        trading_days=inputs.get("trading_days"),
        saved_indicators=inputs.get("saved_indicators"))


def append_context_values(context, code, *, jgb_fetcher=None,
                          edinet_fetcher=None, jquants_fetcher=None,
                          timeout_seconds=TUNING.ai_context.fetch_timeout_seconds,
                          indicator_inputs=None,
                          qualitative_item_keys=None,
                          include_document_index=False,
                          document_index_fetcher=None):
    """文脈の後ろへ国債利回り・EDINET財務系列・業績予想・
    計算済み指標を足す。

    蓄積書類索引は AI相談だけが include_document_index=True で
    有効化する（Issue #994）。スクリーニングの常時文脈には
    入れないため既定は無効で、無効時は取得関数も呼ばない。
    """
    jgb = jgb_fetcher if jgb_fetcher is not None \
        else fetch_latest_jgb_10y_yield
    edinet = edinet_fetcher if edinet_fetcher is not None \
        else fetch_financial_series
    jquants = jquants_fetcher if jquants_fetcher is not None \
        else fetch_latest_forecast
    executor = ThreadPoolExecutor(
        max_workers=4 if include_document_index else 3)
    # 定性情報の供給範囲は指定時だけ渡す。未指定時は従来どおり
    # code だけを渡し、既存の差し替え境界を壊さない（#993）。
    if qualitative_item_keys is None:
        edinet_future = executor.submit(edinet, code)
    else:
        edinet_future = executor.submit(
            edinet, code,
            qualitative_item_keys=qualitative_item_keys)
    futures = {"jgb": executor.submit(jgb),
               "edinet": edinet_future,
               "jquants": executor.submit(jquants, code)}
    if include_document_index:
        index_fetcher = document_index_fetcher \
            if document_index_fetcher is not None \
            else fetch_document_index
        futures["document_index"] = executor.submit(
            index_fetcher, code)
    deadline = time.monotonic() + timeout_seconds
    outcomes = {}
    for name, future in futures.items():
        try:
            outcomes[name] = (
                future.result(
                    timeout=max(0.0, deadline - time.monotonic())),
                None)
        except Exception as e:
            outcomes[name] = (None, e)
    # 上限を超えた取得は待たない（取得側は自身の上限で終わる）。
    executor.shutdown(wait=False, cancel_futures=True)
    jgb_result, jgb_error = outcomes["jgb"]
    edinet_result, edinet_error = outcomes["edinet"]
    jquants_result, jquants_error = outcomes["jquants"]
    sections = [
        _safe_section(
            _JGB_LABEL, _JGB_SOURCE, code,
            lambda: _jgb_section(jgb_result, jgb_error, code,
                                 timeout_seconds)),
        _safe_section(
            _EDINET_LABEL, _EDINET_SOURCE, code,
            lambda: _edinet_section(edinet_result, edinet_error, code,
                                    timeout_seconds)),
        _safe_section(
            _JQUANTS_LABEL, _JQUANTS_SOURCE, code,
            lambda: _jquants_section(jquants_result, jquants_error,
                                     code, timeout_seconds)),
    ]
    if include_document_index:
        index_result, index_error = outcomes["document_index"]
        sections.append(_safe_section(
            _DOCUMENT_INDEX_LABEL, _DOCUMENT_INDEX_SOURCE, code,
            lambda: _document_index_section(
                index_result, index_error, code, timeout_seconds)))
    sections.append(
        _safe_section(
            _INDICATORS_LABEL, _INDICATORS_SOURCE, code,
            lambda: _indicator_section(
                edinet_result, indicator_inputs, jquants_result,
                jquants_error, timeout_seconds)))
    return context + "\n\n" + "\n\n".join(sections)
