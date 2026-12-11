"""開示書類の財務系列を返すAI相談ツール側の入口（Issue #432 PR2）。

web側は解析用DBへ銘柄コードで問い合わせるだけとし、APIキーは
持たない。キャッシュが無い／古い場合はジョブ表へ抽出を依頼し、
短時間ポーリングして待つ。間に合わなければ「準備中」（古い
キャッシュがあれば「更新中」と明示して併せて）返し、相談を
失敗にしない。どの状態でも例外は投げない。
"""

import os
import re
import time
from decimal import Decimal
from functools import partial

import psycopg
from psycopg.rows import dict_row

from app.edinet_financials import get_cached_series, request_extraction
from app.edinet_index import normalize_stock_code

DEFAULT_POLL_TIMEOUT_SECONDS = 45.0
DEFAULT_POLL_INTERVAL_SECONDS = 1.0

_CODE_RE = re.compile(r"^[0-9A-Z]{4}$")
_MISSING_NOTE = "この情報は不足として明示し、推測で補わないでください。"

_ITEM_LABELS = [
    ("operating_cash_flow", "営業CF"),
    ("investing_cash_flow", "投資CF"),
    ("financing_cash_flow", "財務CF"),
    ("capex_tangible", "設備投資（有形固定資産の取得）"),
    ("capex_intangible", "設備投資（無形固定資産の取得）"),
    ("depreciation_amortization", "減価償却費"),
    ("net_sales", "売上高"),
    ("operating_income", "営業利益"),
    ("profit_attributable_to_owners", "親会社株主に帰属する純利益"),
    ("cash_and_cash_equivalents", "現金及び現金同等物残高"),
    ("cash_and_deposits", "現金及び預金"),
    ("net_assets", "純資産"),
    ("shareholders_equity", "株主資本"),
    ("dividends_paid", "配当金支払額"),
    ("short_term_loans", "有利子負債：短期借入金"),
    ("current_portion_of_long_term_loans",
     "有利子負債：1年内返済予定長期借入金"),
    ("long_term_loans", "有利子負債：長期借入金"),
    ("current_portion_of_bonds", "有利子負債：1年内償還予定社債"),
    ("bonds_payable", "有利子負債：社債"),
]


def format_financial_series(result):
    """get_cached_series の結果をモデル向け文字列にする純粋関数。

    単位は百万円と明示し、項目×期間の表で年度系列と直近の
    中間期を示す。単体の期間はその旨を明示し、行なしの
    有利子負債構成要素は「行なし」、値が「－」の項目は「－」と
    示す（0と断定しない）。
    """
    lines = [
        f"銘柄コード {result['stock_code']} の開示書類の財務系列"
        "（出典: EDINET、単位: 百万円）",
        "連結を優先し、単体しか無い期間は「単体」と明示しています。"
        "書類に項目の行が無い場合はその旨を、行があって値が"
        "示されていない場合は横棒で示します（0と断定しません）。",
    ]
    annual = result.get("annual") or []
    if annual:
        lines += ["", "## 年度系列（最大10年分）", ""]
        lines += _period_table(annual)
    interim = result.get("interim")
    if interim is not None:
        lines += ["", "## 直近の中間期", ""]
        lines += _period_table([interim])
    if not annual and interim is None:
        lines += ["", "財務系列のデータがありません。"]
    lines += ["", "出典（EDINET）:"]
    for period in [*annual, *([interim] if interim else [])]:
        source = period["source"]
        submit = source.get("submit_datetime")
        submit_text = submit.date().isoformat() if submit else "不明"
        lines.append(
            f"- 対象期間 {_date_text(period['period_start'])}〜"
            f"{_date_text(period['period_end'])}: "
            f"{source.get('doc_description') or '開示書類'}"
            f"（提出日 {submit_text}）")
    return "\n".join(lines)


def _period_table(periods):
    headers = ["項目"] + [
        f"{_date_text(p['period_end'])}"
        f"（{_date_text(p['period_start'])}〜"
        f"{_date_text(p['period_end'])}、{_basis_label(p)}）"
        for p in periods]
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "---|" * len(headers)]
    for key, label in _ITEM_LABELS:
        cells = [label] + [_value_text(p, key) for p in periods]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def _basis_label(period):
    return "単体" if period.get("basis") == "non_consolidated" else "連結"


def _date_text(value):
    return value.isoformat() if value else "不明"


def _value_text(period, key):
    if key in (period.get("absent_items") or []):
        return "行なし"
    value = (period.get("values") or {}).get(key)
    if value is None:
        return "－"
    millions = (Decimal(value) / Decimal(1_000_000)).normalize()
    return f"{millions:,f}"


def fetch_financial_series(stock_code, *, db=None,
                           timeout_seconds=DEFAULT_POLL_TIMEOUT_SECONDS,
                           poll_interval_seconds=
                           DEFAULT_POLL_INTERVAL_SECONDS,
                           sleep=None, monotonic=None):
    """web側の入口。キャッシュ参照・依頼・ポーリングを行い、
    モデルへ返す文字列と状態を返す。例外は投げない。"""
    code = normalize_stock_code(stock_code)
    if code is None or not _CODE_RE.match(code):
        reason = "銘柄コードは英数字4文字で指定してください"
        return _result("invalid", code, f"{reason}。{_MISSING_NOTE}",
                       reason)
    factory = db
    if factory is None:
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            reason = ("ANALYSIS_DATABASE_URL が未設定のため"
                      "開示書類の財務系列を取得できません")
            return _result("unavailable", code,
                           f"{reason}。{_MISSING_NOTE}", reason)
        factory = partial(psycopg.connect, url, row_factory=dict_row,
                          connect_timeout=5)
    sleep_fn = sleep if sleep is not None else time.sleep
    monotonic_fn = monotonic if monotonic is not None else time.monotonic
    conn = None
    try:
        conn = factory()
        return _poll(conn, code, timeout_seconds,
                     poll_interval_seconds, sleep_fn, monotonic_fn)
    except Exception as e:
        # 接続URL・パスワードを含む例外文字列は出さない。
        reason = ("解析用DBへ接続できないため開示書類の財務系列を"
                  f"取得できません（{type(e).__name__}）")
        return _result("unavailable", code,
                       f"{reason}。{_MISSING_NOTE}", reason)
    finally:
        if conn is not None:
            conn.close()


def _result(status, code, text, reason):
    return {"status": status, "stock_code": code, "text": text,
            "reason": reason}


def _poll(conn, code, timeout_seconds, poll_interval_seconds,
          sleep_fn, monotonic_fn):
    deadline = monotonic_fn() + timeout_seconds
    cached = get_cached_series(conn, code)
    conn.rollback()
    settled = _settled_result(cached, code)
    if settled is not None:
        return settled
    request_extraction(conn, code)
    conn.commit()
    while True:
        remaining = deadline - monotonic_fn()
        if remaining <= 0:
            break
        sleep_fn(min(poll_interval_seconds, remaining))
        cached = get_cached_series(conn, code)
        conn.rollback()
        settled = _settled_result(cached, code)
        if settled is not None:
            return settled
        job = cached.get("job") or {}
        if job.get("status") == "failed":
            reason = job.get("reason") or "財務系列の抽出に失敗しました"
            return _result(
                "failed", code,
                f"開示書類の財務系列を取得できませんでした。"
                f"理由: {reason}。{_MISSING_NOTE}", reason)
    if cached["annual"] or cached["interim"] is not None:
        return _result(
            "stale", code,
            "開示書類の財務系列は更新中です。以下は更新前の"
            "キャッシュです。最新分は不足として明示し、"
            "推測で補わないでください。\n\n"
            + format_financial_series(cached),
            "抽出が完了する前に待ち時間が切れました")
    reason = "開示書類の財務系列は準備中です（抽出を依頼済み）"
    return _result("pending", code, f"{reason}。{_MISSING_NOTE}", reason)


def _settled_result(cached, code):
    """確定状態なら返却dict、未確定（missing／stale／failed）ならNone。"""
    status = cached["status"]
    if status == "ok":
        return _result("ok", code, format_financial_series(cached), None)
    if status in ("ifrs", "no_documents"):
        reason = cached["reason"] or "開示書類の財務系列を取得できません"
        return _result(status, code, f"{reason}。{_MISSING_NOTE}", reason)
    return None
