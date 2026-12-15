"""計算済み指標を文脈へ渡すための純粋な計算と文面組み立て（#472）。

今の文脈のデータ（現在値・1株配当・EDINET財務系列の直近年度と
前年度）から決定的に作れる指標だけをプログラムで計算し、入力と
式・出典・時点付きで1指標1行に組み立てる。入力が欠ける指標や
倍率・成長率に意味が無い指標は、値を捏造せず不足／算出不可として
理由付きで明示する。DBやネットワークには依存しない。
"""
from datetime import date, datetime
from decimal import Decimal

from app.formatting import fmt_price
from app.timezones import JST

_HEADER = (
    "## 計算済み指標\n"
    "プログラムで計算した指標です。入力が欠ける指標は不足として"
    "明示し、推測で補わないでください。財務系列の金額の入力は"
    "百万円単位で示します（現在値・1株配当（会社予想）・"
    "EPS（実績）・BPSは円、"
    "発行済株式総数は株）。")


def build_indicator_section(price, dividend, annual):
    """現在値・1株配当・年度系列から計算済み指標の節を組み立てる。

    price は {"value": 円, "as_of": date/datetime, "source": 文言}
    か None、dividend は {"value": 円, "source": 文言} か None、
    annual は古い順の期間 dict の列（values は円・EPS は円／株・
    発行済株式総数は株）か None／空列。
    """
    periods = list(annual) if annual else []
    ctx = {
        "price": price,
        "dividend": dividend,
        "latest": periods[-1] if periods else None,
        "prior": periods[-2] if len(periods) >= 2 else None,
    }
    lines = [
        _per_line(ctx),
        "- 会社予想PER: 不足（予想EPSが文脈に無いため"
        "算出できません）",
        _pbr_line(ctx),
        _yield_line(ctx),
        _roe_line(ctx),
        _equity_ratio_line(ctx),
        _operating_margin_line(ctx),
        _growth_line(ctx, "売上高成長率", "net_sales", "売上高"),
        _growth_line(ctx, "営業利益成長率", "operating_income",
                     "営業利益"),
        _growth_line(ctx, "純利益成長率",
                     "profit_attributable_to_owners",
                     "親会社株主に帰属する純利益"),
        _market_cap_line(ctx),
    ]
    return _HEADER + "\n" + "\n".join(lines)


# ---------------------------------------------------------------- 入力

def _value(period, key):
    """期間の項目値。行なし・「－」・キー無しは欠けたものとして None。"""
    if period is None or key in (period.get("absent_items") or []):
        return None
    values = period.get("values") or {}
    if key not in values or values[key] is None:
        return None
    return float(values[key])


def _price_value(ctx):
    price = ctx["price"] or {}
    value = price.get("value")
    if value is None or float(value) <= 0:
        return None
    return float(value)


def _dividend_value(ctx):
    dividend = ctx["dividend"] or {}
    value = dividend.get("value")
    return None if value is None else float(value)


def _missing(label, reasons, kind="不足"):
    return f"- {label}: {kind}（{'、'.join(reasons)}）"


def _item_missing(ctx, item):
    if ctx["latest"] is None:
        return f"EDINET財務系列の直近年度が無いため{item}が不足しています"
    return f"直近年度の{item}が無いため算出できません"


def _price_missing():
    return "現在値が無い（または0以下）ため算出できません"


# ---------------------------------------------------------------- 整形

def _yen(value):
    return f"{fmt_price(value)}円"


def _millions(value):
    millions = (Decimal(str(value)) / Decimal(1_000_000)).normalize()
    return f"{millions:,f}百万円"


def _shares(value):
    return f"{int(value):,}株"


def _date_text(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(JST)
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10] if value else "不明"


def _period_end(period):
    return _date_text(period.get("period_end")) if period else "不明"


def _price_note(ctx):
    price = ctx["price"] or {}
    as_of = price.get("as_of")
    source = price.get("source") or "現在値"
    if as_of is None:
        return (f"現在値の時点（取得日時）: 不明"
                f"（取得日時が取れていません、{source}）")
    if isinstance(as_of, datetime):
        if as_of.tzinfo is not None:
            as_of = as_of.astimezone(JST)
        text = as_of.isoformat(sep=" ", timespec="seconds")
    else:
        text = _date_text(as_of)
    return f"現在値の時点（取得日時）: {text}（{source}）"


def _edinet_note(ctx, item):
    return (f"{item}は直近年度（期末 {_period_end(ctx['latest'])}）、"
            "出典: EDINET財務系列")


# ---------------------------------------------------------------- 指標

def _per_line(ctx):
    price = _price_value(ctx)
    eps = _value(ctx["latest"], "basic_eps")
    reasons = []
    if price is None:
        reasons.append(_price_missing())
    if eps is None:
        reasons.append(_item_missing(ctx, "EPS（基本EPS）"))
    if reasons:
        return _missing("PER（実績）", reasons)
    if eps <= 0:
        return _missing(
            "PER（実績）",
            [f"直近年度のEPSが0以下（{_yen(eps)}）のため"
             "倍率に意味がありません"], kind="算出不可")
    return (f"- PER（実績）: {price / eps:.2f}倍"
            f"（現在値 {_yen(price)} ÷ EPS {_yen(eps)}"
            "（EPSは実績で、予想EPSではありません）。"
            f"{_price_note(ctx)}、{_edinet_note(ctx, 'EPS')}）")


def _pbr_line(ctx):
    price = _price_value(ctx)
    equity = _value(ctx["latest"], "shareholders_equity")
    shares = _value(ctx["latest"], "issued_shares")
    reasons = []
    if price is None:
        reasons.append(_price_missing())
    if equity is None:
        reasons.append(_item_missing(ctx, "株主資本"))
    if shares is None:
        reasons.append(_item_missing(ctx, "発行済株式総数"))
    if reasons:
        return _missing("PBR", reasons)
    if equity <= 0 or shares <= 0:
        return _missing(
            "PBR",
            ["株主資本または発行済株式総数が0以下のため"
             "BPSに意味がありません"], kind="算出不可")
    bps = equity / shares
    return (f"- PBR: {price / bps:.2f}倍"
            f"（現在値 {_yen(price)} ÷ BPS {_yen(bps)}。"
            f"BPS = 株主資本 {_millions(equity)} ÷ 発行済株式総数 "
            f"{_shares(shares)}（自己株式を含む発行済株式総数を使用）。"
            f"{_price_note(ctx)}、"
            f"{_edinet_note(ctx, '株主資本・発行済株式総数')}）")


def _yield_line(ctx):
    price = _price_value(ctx)
    dividend = _dividend_value(ctx)
    reasons = []
    if dividend is None:
        reasons.append(
            "1株配当（会社予想）が無いため算出できません")
    if price is None:
        reasons.append(_price_missing())
    if reasons:
        return _missing("配当利回り", reasons)
    source = (ctx["dividend"] or {}).get("source") or "配当マスタ"
    return (f"- 配当利回り: {dividend / price * 100:.2f}%"
            "（会社予想配当で計算。"
            f"1株配当（会社予想） {_yen(dividend)} ÷ "
            f"現在値 {_yen(price)}。"
            f"配当の出所: {source}、{_price_note(ctx)}）")


def _ratio_line(ctx, label, numerator_key, numerator_item,
                denominator_key, denominator_item, note_item,
                suffix=""):
    numerator = _value(ctx["latest"], numerator_key)
    denominator = _value(ctx["latest"], denominator_key)
    reasons = []
    if numerator is None:
        reasons.append(_item_missing(ctx, numerator_item))
    if denominator is None:
        reasons.append(_item_missing(ctx, denominator_item))
    if reasons:
        return _missing(label, reasons)
    if denominator <= 0:
        return _missing(
            label,
            [f"{denominator_item}が0以下のため比率に意味がありません"],
            kind="算出不可")
    return (f"- {label}: {numerator / denominator * 100:.2f}%"
            f"（{numerator_item} {_millions(numerator)} ÷ "
            f"{denominator_item} {_millions(denominator)}。"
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
        return _missing(label, [_item_missing(ctx, item)])
    if ctx["prior"] is None:
        return _missing(
            label, ["前年度の財務系列が無いため前年比は算出できません"])
    incomparable = _comparable(ctx)
    if incomparable is not None:
        return _missing(label, [incomparable])
    latest = _value(ctx["latest"], key)
    prior = _value(ctx["prior"], key)
    reasons = []
    if latest is None:
        reasons.append(_item_missing(ctx, item))
    if prior is None:
        reasons.append(f"前年度の{item}が無いため算出できません")
    if reasons:
        return _missing(label, reasons)
    if prior <= 0:
        return _missing(
            label,
            [f"前年度の{item}が0以下のため成長率に意味がありません"],
            kind="算出不可")
    growth = (latest - prior) / prior * 100
    return (f"- {label}（前年比）: {growth:+.2f}%"
            f"（{item} {_millions(latest)}"
            f"（期末 {_period_end(ctx['latest'])}）÷ 前年度 "
            f"{_millions(prior)}（期末 {_period_end(ctx['prior'])}）"
            " − 1。出典: EDINET財務系列）")


def _market_cap_line(ctx):
    price = _price_value(ctx)
    shares = _value(ctx["latest"], "issued_shares")
    reasons = []
    if price is None:
        reasons.append(_price_missing())
    if shares is None:
        reasons.append(_item_missing(ctx, "発行済株式総数"))
    if reasons:
        return _missing("時価総額", reasons)
    if shares <= 0:
        return _missing(
            "時価総額",
            ["発行済株式総数が0以下のため算出できません"],
            kind="算出不可")
    cap = price * shares
    return (f"- 時価総額: {_millions(cap)}"
            f"（現在値 {_yen(price)} × 発行済株式総数 "
            f"{_shares(shares)}（自己株式を含む発行済株式総数を使用）。"
            f"{_price_note(ctx)}、{_edinet_note(ctx, '発行済株式総数')}）")
