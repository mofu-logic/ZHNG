"""開示書類の財務系列を返すAI相談ツール側の入口（#432 PR2、#437）。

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

from app.core.ai_dividend_history import format_dividend_history
from app.core.ai_qualitative_history import format_qualitative_history
from app.core.ai_segment_composition import format_segment_composition
from app.edinet_financials import get_cached_series, request_extraction
from app.edinet_index import normalize_stock_code
from app.tuning import TUNING

__all__ = [
    "DEFAULT_POLL_INTERVAL_SECONDS", "DEFAULT_POLL_TIMEOUT_SECONDS",
    "fetch_financial_series",
    "format_financial_series",
]

# 値は tuning.toml が正（Issue #740）。解析用DBへの問い合わせ
# 間隔であり、EDINET API の取得間隔ではない。
DEFAULT_POLL_TIMEOUT_SECONDS = TUNING.edinet_financials.poll_timeout_seconds
DEFAULT_POLL_INTERVAL_SECONDS = TUNING.edinet_financials.poll_interval_seconds

_CODE_RE = re.compile(r"^[0-9A-Z]{4}$")
_MISSING_NOTE = "この情報は不足として明示し、推測で補わないでください。"

# (項目キー, ラベル, 表示する会計基準)。"japanese" は日本基準
# （基準不明の旧キャッシュ含む）期間、"ifrs" はIFRS期間、
# "both" は両方で出す行。IFRS期間では現金及び預金と日本基準の
# 有利子負債5区分を出さず、合算・集約・リース負債の行を出す。
_ITEM_LABELS = [
    ("operating_cash_flow", "営業CF", "both"),
    ("investing_cash_flow", "投資CF", "both"),
    ("financing_cash_flow", "財務CF", "both"),
    ("capex_tangible", "設備投資（有形固定資産の取得）", "both"),
    ("capex_intangible", "設備投資（無形固定資産の取得）", "both"),
    ("capex_combined", "設備投資（有形・無形合算）", "ifrs"),
    ("depreciation_amortization", "減価償却費", "both"),
    ("net_sales", "売上高", "both"),
    # 損益・貸借・CFの内訳（#941で蓄積、#950で供給）。
    # 経常利益・特別損益は日本基準の区分でIFRSには無い。
    # 営業債権及びその他の債権・営業債務及びその他の債務は
    # IFRSの表示で、売上債権・仕入債務と意味が違うため分ける。
    ("gross_profit", "売上総利益", "both"),
    ("selling_general_administrative_expenses", "販管費", "both"),
    ("operating_income", "営業利益", "both"),
    ("ordinary_income", "経常利益", "japanese"),
    ("extraordinary_income", "特別利益", "japanese"),
    ("extraordinary_loss", "特別損失", "japanese"),
    ("profit_before_tax", "税引前利益", "both"),
    ("income_taxes", "法人税", "both"),
    ("profit_attributable_to_owners", "親会社株主に帰属する純利益",
     "both"),
    ("profit_attributable_to_noncontrolling_interests",
     "非支配株主に帰属する当期純利益", "both"),
    ("comprehensive_income", "包括利益", "both"),
    ("current_assets", "流動資産", "both"),
    ("current_liabilities", "流動負債", "both"),
    ("inventories", "棚卸資産", "both"),
    ("trade_receivables", "売上債権", "both"),
    ("trade_payables", "仕入債務", "both"),
    ("trade_and_other_receivables", "営業債権及びその他の債権",
     "ifrs"),
    ("trade_and_other_payables", "営業債務及びその他の債務",
     "ifrs"),
    ("property_plant_and_equipment", "有形固定資産", "both"),
    ("investment_securities", "投資有価証券", "both"),
    ("retained_earnings", "利益剰余金", "both"),
    ("noncontrolling_interests", "非支配株主持分", "both"),
    ("retirement_benefit_liability", "退職給付負債", "both"),
    ("interest_and_dividends_received", "利息・配当の受取額",
     "both"),
    ("interest_paid", "利息支払額", "both"),
    ("income_taxes_paid", "法人税支払額", "both"),
    ("treasury_stock_purchase", "自己株式取得額", "both"),
    ("proceeds_from_share_issuance", "株式発行収入", "both"),
    ("cash_and_cash_equivalents", "現金及び現金同等物残高", "both"),
    ("cash_and_deposits", "現金及び預金", "japanese"),
    ("net_assets", "純資産", "both"),
    ("shareholders_equity", "株主資本", "both"),
    # 評価・換算差額等は日本基準だけ（IFRSは親会社帰属持分に
    # その他の資本の構成要素が含まれるため行を出さない、#585）。
    ("valuation_and_translation_adjustments", "評価・換算差額等",
     "japanese"),
    ("dividends_paid", "配当金支払額", "both"),
    ("short_term_loans", "有利子負債：短期借入金", "japanese"),
    ("current_portion_of_long_term_loans",
     "有利子負債：1年内返済予定長期借入金", "japanese"),
    ("long_term_loans", "有利子負債：長期借入金", "japanese"),
    ("current_portion_of_bonds", "有利子負債：1年内償還予定社債",
     "japanese"),
    ("bonds_payable", "有利子負債：社債", "japanese"),
    ("interest_bearing_liabilities_current", "有利子負債（流動）",
     "ifrs"),
    ("interest_bearing_liabilities_noncurrent", "有利子負債（非流動）",
     "ifrs"),
    ("lease_liabilities_current", "リース負債（流動）", "ifrs"),
    ("lease_liabilities_noncurrent", "リース負債（非流動）", "ifrs"),
    # Issue #472: 総資産は百万円、EPSは円、発行済株式総数は株
    # （自己株式を含む総数）で、ラベルに単位を明示する。
    ("total_assets", "総資産", "both"),
    ("basic_eps", "1株当たり当期純利益（EPS、円）", "both"),
    ("diluted_eps", "希薄化後1株当たり当期純利益（円）", "both"),
    ("issued_shares", "発行済株式総数（自己株式を含む、株）", "both"),
    ("treasury_shares", "自己株式数（株）", "both"),
]

_STANDARD_LABELS = {
    "japanese": "日本基準",
    "ifrs": "IFRS",
    "us_gaap": "米国基準",
}


def format_financial_series(result,
                            qualitative_item_keys=None):
    """get_cached_series の結果をモデル向け文字列にする純粋関数。

    単位は百万円と明示し（EPSは円、発行済株式総数・自己株式数は株で
    ラベルに明示）、項目×期間の表で年度系列と直近の中間期を
    示す。単体の期間はその旨を明示し、行が無い項目は「行なし」、
    値が「－」の項目は「－」と示す（0と断定しない）。新項目を
    持たない古い形式の values でも、新項目は「行なし」と示す。
    年度系列の後に配当履歴の小節を続ける（#523。財務系列の表へ
    配当行は足さず、二重表示を避ける）。その後に定性情報の
    小節を最新有報分だけ続ける（#541、#951）。供給範囲は
    qualitative_item_keys で選び、既定は従来7項目、AI相談
    経路は27項目すべてを指定する（#993）。
    """
    lines = [
        f"銘柄コード {result['stock_code']} の開示書類の財務系列"
        "（出典: EDINET、単位: 百万円。ただしEPSは円、"
        "発行済株式総数・自己株式数は株）",
        "連結を優先し、単体しか無い期間は「単体」と明示しています。"
        "書類に項目の行が無い場合はその旨を、行があって値が"
        "示されていない場合は横棒で示します（0と断定しません）。",
    ]
    annual = result.get("annual") or []
    interim = result.get("interim")
    periods = [*annual, *([interim] if interim else [])]
    if any(p.get("accounting_standard") == "ifrs" for p in periods):
        lines.append(
            "注記: IFRS採用企業ではIFRS期間のみを表示し、"
            "移行前の期間は欠損として表示しません。")
        if any(p.get("accounting_standard") == "ifrs"
               and "capex_combined" not in (p.get("absent_items") or [])
               for p in periods):
            lines.append(
                "注記: 設備投資（有形・無形合算）は、企業によって"
                "投資不動産の取得を含む場合があります。")
    if annual:
        lines += ["", "## 年度系列（最大10年分）", ""]
        lines += _period_table(annual)
    if interim is not None:
        lines += ["", "## 直近の中間期", ""]
        lines += _period_table([interim])
    if not annual and interim is None:
        lines += ["", "財務系列のデータがありません。"]
    if annual:
        lines += format_dividend_history(annual)
        lines += format_segment_composition(annual)
    lines += format_qualitative_history(
        result.get("qualitative_history"),
        item_keys=qualitative_item_keys)
    lines += ["", "出典（EDINET）:"]
    for period in periods:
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
    standards = {p.get("accounting_standard") for p in periods}
    for key, label, scope in _ITEM_LABELS:
        if not _row_shown(scope, standards):
            continue
        cells = [_row_label(key, label, standards)] + [
            _value_text(p, key) for p in periods]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def _row_shown(scope, standards):
    if scope == "ifrs":
        return "ifrs" in standards
    if scope == "japanese":
        return bool(standards - {"ifrs"})
    return True


def _row_label(key, label, standards):
    """株主資本行はIFRS期間ではIFRSの概念のラベルに切り替える。"""
    if key != "shareholders_equity":
        return label
    if standards == {"ifrs"}:
        return "親会社所有者帰属持分"
    if "ifrs" in standards:
        return "株主資本（IFRS期間は親会社所有者帰属持分）"
    return label


def _basis_label(period):
    basis = "単体" if period.get("basis") == "non_consolidated" \
        else "連結"
    standard = _STANDARD_LABELS.get(period.get("accounting_standard"))
    return f"{basis}・{standard}" if standard else basis


def _date_text(value):
    return value.isoformat() if value else "不明"


def _value_text(period, key):
    values = period.get("values") or {}
    # 古い形式の values にキー自体が無い項目も「行なし」と明示する
    # （欠けたまま黙って渡さない、#472）。
    if key in (period.get("absent_items") or []) or key not in values:
        return "行なし"
    value = values.get(key)
    if value is None:
        return "－"
    if key in ("basic_eps", "diluted_eps", "issued_shares",
               "treasury_shares"):
        # 発行済株式総数は端数のある口数（REIT等）を切り捨て
        # ない（#523修正）。
        return f"{Decimal(str(value)).normalize():,f}"
    millions = (Decimal(value) / Decimal(1_000_000)).normalize()
    return f"{millions:,f}"


def fetch_financial_series(stock_code, *, db=None,
                           timeout_seconds=DEFAULT_POLL_TIMEOUT_SECONDS,
                           poll_interval_seconds=
                           DEFAULT_POLL_INTERVAL_SECONDS,
                           sleep=None, monotonic=None,
                           qualitative_item_keys=None):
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
                     poll_interval_seconds, sleep_fn, monotonic_fn,
                     qualitative_item_keys)
    except Exception as e:
        # 接続URL・パスワードを含む例外文字列は出さない。
        reason = ("解析用DBへ接続できないため開示書類の財務系列を"
                  f"取得できません（{type(e).__name__}）")
        return _result("unavailable", code,
                       f"{reason}。{_MISSING_NOTE}", reason)
    finally:
        if conn is not None:
            conn.close()


def _result(status, code, text, reason, series=None):
    # series は計算済み指標（#472）へ渡す構造化データ。取得できた
    # 場合（ok／stale）だけ {"annual": [...], "interim": ...} で、
    # 取れなかった場合は None。テキストを解析し直させない。
    return {"status": status, "stock_code": code, "text": text,
            "reason": reason, "series": series}


def _series(cached):
    return {"annual": cached.get("annual") or [],
            "interim": cached.get("interim")}


def _get_cached(conn, code, qualitative_item_keys):
    # 供給範囲は指定時だけ渡す。未指定時は従来どおりの呼び出し
    # 形にし、既存の差し替え境界を壊さない（#993）。
    if qualitative_item_keys is None:
        return get_cached_series(conn, code)
    return get_cached_series(
        conn, code, qualitative_item_keys=qualitative_item_keys)


def _poll(conn, code, timeout_seconds, poll_interval_seconds,
          sleep_fn, monotonic_fn, qualitative_item_keys=None):
    deadline = monotonic_fn() + timeout_seconds
    cached = _get_cached(conn, code, qualitative_item_keys)
    conn.rollback()
    settled = _settled_result(cached, code, qualitative_item_keys)
    if settled is not None:
        return settled
    request_extraction(conn, code)
    conn.commit()
    while True:
        remaining = deadline - monotonic_fn()
        if remaining <= 0:
            break
        sleep_fn(min(poll_interval_seconds, remaining))
        cached = _get_cached(conn, code, qualitative_item_keys)
        conn.rollback()
        settled = _settled_result(
            cached, code, qualitative_item_keys)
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
            + format_financial_series(
                cached,
                qualitative_item_keys=qualitative_item_keys),
            "抽出が完了する前に待ち時間が切れました",
            series=_series(cached))
    reason = "開示書類の財務系列は準備中です（抽出を依頼済み）"
    return _result("pending", code, f"{reason}。{_MISSING_NOTE}", reason)


def _settled_result(cached, code, qualitative_item_keys=None):
    """確定状態なら返却dict、未確定（missing／stale／failed）ならNone。"""
    status = cached["status"]
    if status == "ok":
        return _result(
            "ok", code,
            format_financial_series(
                cached,
                qualitative_item_keys=qualitative_item_keys),
            None, series=_series(cached))
    if status == "unsupported":
        # 定性情報は会計基準によらないため、財務系列が対象外でも
        # 最新有報分を供給する（#541）。
        reason = cached["reason"] or "開示書類の財務系列を取得できません"
        text = f"{reason}。{_MISSING_NOTE}\n" + "\n".join(
            format_qualitative_history(
                cached.get("qualitative_history"),
                item_keys=qualitative_item_keys))
        return _result(status, code, text, reason)
    if status == "no_documents":
        reason = cached["reason"] or "開示書類の財務系列を取得できません"
        return _result(status, code, f"{reason}。{_MISSING_NOTE}", reason)
    return None
