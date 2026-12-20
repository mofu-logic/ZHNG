"""計算済み指標を文脈へ渡すための純粋な計算と文面組み立て（#472）。

今の文脈のデータ（現在値・1株配当・EDINET財務系列の直近年度と
前年度・J-Quants最新予想）から決定的に作れる指標だけをプログラム
で計算し、入力と式・出典・時点付きで1指標1行に組み立てる。入力が
欠ける指標や倍率・成長率に意味が無い指標は、値を捏造せず不足／
算出不可として理由付きで明示する。DBやネットワークには依存しない。

実績はEDINETを正、予想・配当予想はJ-Quantsを正とする
（#489、#502）。予想の行には予想であること・対象期間・開示日・
12週間遅延を明示する。
"""
from datetime import date

from app.core.ai_context_forecast_indicators import (
    forecast_growth_line, forecast_margin_line,
    forecast_payout_line, forecast_per_line)
from app.core.ai_context_indicator_common import (
    dividend_value, millions, missing_line, period_end,
    period_value, price_missing, price_note, price_value,
    shares as _shares, yen)
from app.core.ai_context_series_indicators import (
    dividend_cagr_line, dividend_change_line, doe_line,
    eps_increase_line, free_cash_flow_line,
    free_cash_flow_per_share_line, trading_value_line)

_HEADER = (
    "## 計算済み指標\n"
    "プログラムで計算した指標です。入力が欠ける指標は不足として"
    "明示し、推測で補わないでください。財務系列と予想の金額の入力は"
    "百万円単位で示します（現在値・1株配当（会社予想）・"
    "EPS（実績・予想）・BPS・1株当たりフリーキャッシュフローは円、"
    "発行済株式総数は株）。")


def build_indicator_section(price, dividend, annual, forecast=None,
                            forecast_reason=None,
                            trading_days=None):
    """現在値・1株配当・年度系列・最新予想から指標の節を組み立てる。

    price は {"value": 円, "as_of": date/datetime, "source": 文言}
    か None、dividend は {"value": 円, "source": 文言} か None、
    annual は古い順の期間 dict の列（values は円・EPS は円／株・
    発行済株式総数は株）か None／空列。forecast は表示期間（当期／
    翌期）の構造化予想（label・period_start・period_end・disc_date・
    dividend_disc_date・sales・operating_income・net_income・eps・
    dividend_annual。金額は円、EPS・配当は円／株）か None で、
    取れない場合は forecast_reason に理由を渡す（#489）。
    trading_days は株式相場表の日次データ（snap_date・close_price・
    volume）の列か None／空列で、順序は問わない（#535）。無い場合は
    20日平均売買代金だけ不足として明示する。
    """
    periods = list(annual) if annual else []
    ctx = {
        "price": price,
        "dividend": dividend,
        "periods": periods,
        "latest": periods[-1] if periods else None,
        "prior": periods[-2] if len(periods) >= 2 else None,
        "forecast": forecast,
        "forecast_reason": forecast_reason,
        "trading_days": trading_days,
    }
    lines = [
        _per_line(ctx),
        forecast_per_line(ctx),
        _pbr_line(ctx),
        _yield_line(ctx),
        forecast_payout_line(ctx),
        _roe_line(ctx),
        _equity_ratio_line(ctx),
        _operating_margin_line(ctx),
        forecast_margin_line(ctx),
        _growth_line(ctx, "売上高成長率", "net_sales", "売上高"),
        _growth_line(ctx, "営業利益成長率", "operating_income",
                     "営業利益"),
        _growth_line(ctx, "純利益成長率",
                     "profit_attributable_to_owners",
                     "親会社株主に帰属する純利益"),
        forecast_growth_line(ctx, "予想売上高成長率", "sales",
                              "売上高", "net_sales"),
        forecast_growth_line(ctx, "予想営業利益成長率",
                              "operating_income", "営業利益",
                              "operating_income"),
        forecast_growth_line(ctx, "予想純利益成長率", "net_income",
                              "純利益",
                              "profit_attributable_to_owners"),
        forecast_growth_line(ctx, "予想EPS成長率", "eps", "EPS",
                              "basic_eps", unit="yen"),
        _market_cap_line(ctx),
        trading_value_line(ctx),
        doe_line(ctx),
        dividend_change_line(ctx),
        eps_increase_line(ctx),
        _debt_to_capital_line(ctx),
        free_cash_flow_line(ctx),
        free_cash_flow_per_share_line(ctx),
        dividend_cagr_line(ctx),
        _price_to_sales_line(ctx),
        _interest_coverage_line(),
    ]
    return _HEADER + "\n" + "\n".join(lines)


def _item_missing(ctx, item):
    if ctx["latest"] is None:
        return f"EDINET財務系列の直近年度が無いため{item}が不足しています"
    return f"直近年度の{item}が無いため算出できません"


def _edinet_note(ctx, item):
    return (f"{item}は直近年度（期末 {period_end(ctx['latest'])}）、"
            "出典: EDINET財務系列")


# ---------------------------------------------------------------- 指標

def _per_line(ctx):
    price = price_value(ctx)
    eps = period_value(ctx["latest"], "basic_eps")
    reasons = []
    if price is None:
        reasons.append(price_missing())
    if eps is None:
        reasons.append(_item_missing(ctx, "EPS（基本EPS）"))
    if reasons:
        return missing_line("PER（実績）", reasons)
    if eps <= 0:
        return missing_line(
            "PER（実績）",
            [f"直近年度のEPSが0以下（{yen(eps)}）のため"
             "倍率に意味がありません"], kind="算出不可")
    return (f"- PER（実績）: {price / eps:.2f}倍"
            f"（現在値 {yen(price)} ÷ EPS {yen(eps)}"
            "（EPSは実績で、予想EPSではありません）。"
            f"{price_note(ctx)}、{_edinet_note(ctx, 'EPS')}）")


def _pbr_line(ctx):
    price = price_value(ctx)
    equity = period_value(ctx["latest"], "shareholders_equity")
    shares = period_value(ctx["latest"], "issued_shares")
    reasons = []
    if price is None:
        reasons.append(price_missing())
    if equity is None:
        reasons.append(_item_missing(ctx, "株主資本"))
    if shares is None:
        reasons.append(_item_missing(ctx, "発行済株式総数"))
    if reasons:
        return missing_line("PBR", reasons)
    if equity <= 0 or shares <= 0:
        return missing_line(
            "PBR",
            ["株主資本または発行済株式総数が0以下のため"
             "BPSに意味がありません"], kind="算出不可")
    bps = equity / shares
    return (f"- PBR: {price / bps:.2f}倍"
            f"（現在値 {yen(price)} ÷ BPS {yen(bps)}。"
            f"BPS = 株主資本 {millions(equity)} ÷ 発行済株式総数 "
            f"{_shares(shares)}（自己株式を含む発行済株式総数を使用）。"
            f"{price_note(ctx)}、"
            f"{_edinet_note(ctx, '株主資本・発行済株式総数')}）")


def _yield_line(ctx):
    price = price_value(ctx)
    dividend = dividend_value(ctx)
    reasons = []
    if dividend is None:
        reasons.append(
            "1株配当（会社予想）が無いため算出できません")
    if price is None:
        reasons.append(price_missing())
    if reasons:
        return missing_line("配当利回り", reasons)
    source = (ctx["dividend"] or {}).get("source") or "最新開示の配当予想"
    return (f"- 配当利回り: {dividend / price * 100:.2f}%"
            "（会社予想配当で計算。"
            f"1株配当（会社予想） {yen(dividend)} ÷ "
            f"現在値 {yen(price)}。"
            f"配当の出所: {source}、{price_note(ctx)}）")


def _ratio_line(ctx, label, numerator_key, numerator_item,
                denominator_key, denominator_item, note_item,
                suffix=""):
    numerator = period_value(ctx["latest"], numerator_key)
    denominator = period_value(ctx["latest"], denominator_key)
    reasons = []
    if numerator is None:
        reasons.append(_item_missing(ctx, numerator_item))
    if denominator is None:
        reasons.append(_item_missing(ctx, denominator_item))
    if reasons:
        return missing_line(label, reasons)
    if denominator <= 0:
        return missing_line(
            label,
            [f"{denominator_item}が0以下のため比率に意味がありません"],
            kind="算出不可")
    return (f"- {label}: {numerator / denominator * 100:.2f}%"
            f"（{numerator_item} {millions(numerator)} ÷ "
            f"{denominator_item} {millions(denominator)}。"
            f"{_edinet_note(ctx, note_item)}{suffix}）")


def _roe_line(ctx):
    return _ratio_line(
        ctx, "ROE", "profit_attributable_to_owners",
        "親会社株主に帰属する純利益", "shareholders_equity",
        "期末株主資本", "純利益・期末株主資本",
        suffix="。期末株主資本ベース")


def _equity_ratio_line(ctx):
    return _ratio_line(
        ctx, "自己資本比率", "shareholders_equity", "株主資本",
        "total_assets", "総資産", "株主資本・総資産")


def _operating_margin_line(ctx):
    return _ratio_line(
        ctx, "営業利益率", "operating_income", "営業利益",
        "net_sales", "売上高", "営業利益・売上高")


def _comparable(ctx):
    """直近年度と前年度が前年比を出せる組み合わせかどうか。"""
    latest, prior = ctx["latest"], ctx["prior"]
    if latest.get("basis") != prior.get("basis"):
        return "連結／単体が前年度と異なるため前年比は算出できません"
    if (latest.get("accounting_standard")
            != prior.get("accounting_standard")):
        return "会計基準が前年度と異なるため前年比は算出できません"
    latest_end, prior_end = latest.get("period_end"), prior.get(
        "period_end")
    if not isinstance(latest_end, date) or not isinstance(
            prior_end, date):
        return "前年度との期間の隔たりを確認できないため算出できません"
    gap_days = (latest_end - prior_end).days
    if not 300 <= gap_days <= 430:
        return "1つ前の期間が前年度ではないため前年比は算出できません"
    latest_start = latest.get("period_start")
    prior_start = prior.get("period_start")
    if not isinstance(latest_start, date) or not isinstance(
            prior_start, date):
        return "期間の長さを確認できないため前年比は算出できません"
    # 決算期変更で9か月決算など期間の長さが違う年度同士は比べない。
    # うるう年や週単位の期末調整による数日の差は許容する。
    latest_days = (latest_end - latest_start).days
    prior_days = (prior_end - prior_start).days
    if abs(latest_days - prior_days) > 7:
        return ("直近年度の期間の長さが前年度と異なるため"
                "前年比は算出できません")
    return None


def _growth_line(ctx, label, key, item):
    if ctx["latest"] is None:
        return missing_line(label, [_item_missing(ctx, item)])
    if ctx["prior"] is None:
        return missing_line(
            label, ["前年度の財務系列が無いため前年比は算出できません"])
    incomparable = _comparable(ctx)
    if incomparable is not None:
        return missing_line(label, [incomparable])
    latest = period_value(ctx["latest"], key)
    prior = period_value(ctx["prior"], key)
    reasons = []
    if latest is None:
        reasons.append(_item_missing(ctx, item))
    if prior is None:
        reasons.append(f"前年度の{item}が無いため算出できません")
    if reasons:
        return missing_line(label, reasons)
    if prior <= 0:
        return missing_line(
            label,
            [f"前年度の{item}が0以下のため成長率に意味がありません"],
            kind="算出不可")
    growth = (latest - prior) / prior * 100
    return (f"- {label}（前年比）: {growth:+.2f}%"
            f"（{item} {millions(latest)}"
            f"（期末 {period_end(ctx['latest'])}）÷ 前年度 "
            f"{millions(prior)}（期末 {period_end(ctx['prior'])}）"
            " − 1。出典: EDINET財務系列）")


def _market_cap_line(ctx):
    price = price_value(ctx)
    shares = period_value(ctx["latest"], "issued_shares")
    reasons = []
    if price is None:
        reasons.append(price_missing())
    if shares is None:
        reasons.append(_item_missing(ctx, "発行済株式総数"))
    if reasons:
        return missing_line("時価総額", reasons)
    if shares <= 0:
        return missing_line(
            "時価総額",
            ["発行済株式総数が0以下のため算出できません"],
            kind="算出不可")
    cap = price * shares
    return (f"- 時価総額: {millions(cap)}"
            f"（現在値 {yen(price)} × 発行済株式総数 "
            f"{_shares(shares)}（自己株式を含む発行済株式総数を使用）。"
            f"{price_note(ctx)}、{_edinet_note(ctx, '発行済株式総数')}）")


# 有利子負債の構成区分（#545）。日本基準は5区分の合計、IFRSは
# 流動・非流動の集約行の合計で、リース負債はどちらも含めない
# （日本基準では抽出しておらず、基準間でそろえるため）。
_JAPANESE_DEBT_ITEMS = (
    ("short_term_loans", "短期借入金"),
    ("current_portion_of_long_term_loans", "1年内返済予定長期借入金"),
    ("long_term_loans", "長期借入金"),
    ("current_portion_of_bonds", "1年内償還予定社債"),
    ("bonds_payable", "社債"),
)
_IFRS_DEBT_ITEMS = (
    ("interest_bearing_liabilities_current", "有利子負債（流動）"),
    ("interest_bearing_liabilities_noncurrent", "有利子負債（非流動）"),
)


def _debt_total(period):
    """直近年度末の有利子負債と定義文・不足理由を返す（#545）。

    行なしの区分は0として扱う。全区分とも行なしの場合も、貸借
    対照表に借入金・社債の行自体が無い形として有利子負債0とし、
    その旨を定義文に明記する（定義補正。株主資本が取れない場合は
    呼び出し側で不足、0以下の場合は算出不可になるため、財務系列
    自体が確認できないときに0.00%とは表示されない）。行があって
    値が「－」の区分は0と断定せず不足とする。IFRS以外の基準
    （基準不明の旧キャッシュ含む）は日本基準の5区分で見る
    （財務系列の表示範囲と同じ扱い）。
    """
    if period.get("accounting_standard") == "ifrs":
        items = _IFRS_DEBT_ITEMS
        definition = "IFRSは有利子負債（流動）＋有利子負債（非流動）"
        all_absent = "両区分とも"
    else:
        items = _JAPANESE_DEBT_ITEMS
        definition = ("日本基準は短期借入金・1年内返済予定長期借入金・"
                      "長期借入金・1年内償還予定社債・社債の合計")
        all_absent = "全区分とも"
    absent = period.get("absent_items") or []
    values = period.get("values") or {}
    total = 0.0
    present = 0
    dash_labels = []
    for key, label in items:
        if key in absent or key not in values:
            continue
        if values[key] is None:
            dash_labels.append(label)
            continue
        total += float(values[key])
        present += 1
    if dash_labels:
        return None, definition, (
            f"{'・'.join(dash_labels)}が「－」のため有利子負債を"
            "算出できません（0と断定しません）")
    if present == 0:
        return 0.0, (
            f"{definition}で、{all_absent}有利子負債の行が無いため"
            "0として計算しています"), None
    return total, f"{definition}（行なしの区分は0として扱います）", None


def _debt_to_capital_line(ctx):
    """Debt-to-Capital（有利子負債÷（有利子負債＋株主資本）、#545）。"""
    latest = ctx["latest"]
    if latest is None:
        return missing_line(
            "Debt-to-Capital",
            [_item_missing(ctx, "有利子負債・株主資本")])
    debt, definition, debt_reason = _debt_total(latest)
    equity = period_value(latest, "shareholders_equity")
    reasons = []
    if debt_reason is not None:
        reasons.append(debt_reason)
    if equity is None:
        reasons.append(_item_missing(ctx, "株主資本"))
    if reasons:
        return missing_line("Debt-to-Capital", reasons)
    if equity <= 0:
        return missing_line(
            "Debt-to-Capital",
            [f"株主資本が0以下（{millions(equity)}）のため"
             "比率に意味がありません"], kind="算出不可")
    if debt + equity <= 0:
        return missing_line(
            "Debt-to-Capital",
            ["有利子負債と株主資本の合計が0以下のため"
             "比率に意味がありません"], kind="算出不可")
    return (f"- Debt-to-Capital: {debt / (debt + equity) * 100:.2f}%"
            f"（有利子負債 {millions(debt)} ÷（有利子負債 "
            f"{millions(debt)}＋株主資本 {millions(equity)}）×100。"
            f"{definition}。リース負債は含めません。"
            f"{_edinet_note(ctx, '有利子負債・株主資本')}）")


def _price_to_sales_line(ctx):
    """P/S（時価総額÷直近年度売上高、#545）。"""
    price = price_value(ctx)
    shares = period_value(ctx["latest"], "issued_shares")
    sales = period_value(ctx["latest"], "net_sales")
    reasons = []
    if price is None:
        reasons.append(price_missing())
    if shares is None:
        reasons.append(_item_missing(ctx, "発行済株式総数"))
    if sales is None:
        reasons.append(_item_missing(ctx, "売上高"))
    if reasons:
        return missing_line("P/S（株価売上高倍率）", reasons)
    invalid = []
    if shares <= 0:
        invalid.append("発行済株式総数が0以下のため算出できません")
    if sales <= 0:
        invalid.append(
            f"売上高が0以下（{millions(sales)}）のため"
            "倍率に意味がありません")
    if invalid:
        return missing_line("P/S（株価売上高倍率）", invalid,
                            kind="算出不可")
    cap = price * shares
    return (f"- P/S（株価売上高倍率）: {cap / sales:.2f}倍"
            f"（時価総額 {millions(cap)} ÷ 売上高 {millions(sales)}。"
            f"時価総額 = 現在値 {yen(price)} × 発行済株式総数 "
            f"{_shares(shares)}（自己株式を含む発行済株式総数を"
            f"使用）。{price_note(ctx)}、"
            f"{_edinet_note(ctx, '売上高・発行済株式総数')}）")


def _interest_coverage_line():
    """インタレスト・カバレッジは支払利息未抽出のため不足（#545）。"""
    return missing_line(
        "インタレスト・カバレッジ",
        ["支払利息を抽出していないため算出できません"
         "（営業利益÷支払利息）"])
