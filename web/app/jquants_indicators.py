"""J-Quants財務サマリーからPBR・自己資本比率・時価総額・ROEを出す（#502）。

蓄積済みの財務サマリー payload（解析用DB）から、項目ごとに値が
空でない最新の開示（開示日・開示時刻・開示番号順）を使って計算
する。無料枠は12週間遅延のため、使った開示日を項目ごとに併せて
返し、画面で出典と遅延を明示できるようにする。NC系（単体）の
項目は使わない。

- PBR = 終値 ÷ BPS。BPS無し／0以下／終値無しは空欄（None）。
- 自己資本比率 = EqAR × 100。payload のEqARの単位は比率
  （例 0.735=73.5%）のため、保存単位は%値（73.5）に変換して
  返す。EqAR=0は0のまま値として保持する。EqAR無しなら同じ
  開示のEqとTAが両方ある場合のみ Eq ÷ TA × 100。
- ROE = payload のROE項目そのもの（計算不要）。通期
  （CurPerType=FY）行のみで、最新の非空ROEを使う。payload の
  単位は比率（例 0.054=5.4%）のため、保存単位は自己資本比率と
  揃えて%値（5.4）に変換して返す。NCROEは使わない。
- 時価総額（百万円） = 終値 × (ShOutFY − TrShFY) ÷ 1,000,000。
  ShOutFYは自己株式を含む期末発行済株式数、TrShFYは期末自己
  株式数（J-Quants公式仕様）。TrShFY空は0とみなさず、計算できる
  開示が無ければ空欄。TrShFY=0は値として計算する。株式数
  （控除後）0以下／終値無しは空欄。

計算できない新しい開示（自己資本比率でEqだけ等、時価総額で
TrShFY空等）は古い値を塞がない。一方、BPS 0以下・株式数0以下
など値はあるが計算できない開示は最新の値として扱い、古い開示へ
遡らず空欄にする。計算できない項目の開示日はNoneとする。
"""
from decimal import Decimal, InvalidOperation

from app.edinet_documents import normalize_stock_code

def _number(payload, key):
    """payloadの項目をDecimalで返す。空ならNone、数値でなければNaN。"""
    value = payload.get(key)
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return Decimal("NaN")
    return number if number.is_finite() else Decimal("NaN")


def _close(close_price):
    if close_price is None:
        return None
    close = Decimal(str(close_price))
    return close if close > 0 else None


def _pbr(rows, close):
    for disc_date, payload in rows:
        bps = _number(payload, "BPS")
        if bps is None:
            continue
        if close is None or bps.is_nan() or bps <= 0:
            return None, None
        return float(close / bps), disc_date
    return None, None


def _equity_ratio(rows):
    for disc_date, payload in rows:
        eqar = _number(payload, "EqAR")
        eq = _number(payload, "Eq")
        ta = _number(payload, "TA")
        if eqar is None and (eq is None or ta is None):
            continue
        if eqar is not None:
            if eqar.is_nan():
                return None, None
            return float(eqar * 100), disc_date
        if eq.is_nan() or ta.is_nan() or ta <= 0:
            return None, None
        return float(eq / ta * 100), disc_date
    return None, None


def _market_cap(rows, close):
    for disc_date, payload in rows:
        issued = _number(payload, "ShOutFY")
        treasury = _number(payload, "TrShFY")
        if issued is None or treasury is None:
            continue
        shares = issued - treasury
        if close is None or shares.is_nan() or shares <= 0:
            return None, None
        return float(close * shares / Decimal(1_000_000)), disc_date
    return None, None


def _roe(rows):
    for disc_date, payload in rows:
        if payload.get("CurPerType") != "FY":
            continue
        roe = _number(payload, "ROE")
        if roe is None:
            continue
        if roe.is_nan():
            return None, None
        return float(roe * 100), disc_date
    return None, None


def latest_indicators(conn, code, close_price):
    """銘柄の最新指標と項目ごとの開示日を返す。

    conn は解析用DB（jquants_fins_summary を持つ）。蓄積が無い
    銘柄は全項目None。close_price は最新終値（無ければNone）。
    """
    rows = conn.execute(
        "SELECT disc_date, payload FROM jquants_fins_summary"
        " WHERE stock_code = %s"
        " ORDER BY disc_date DESC, disc_time DESC NULLS LAST,"
        " disc_no DESC",
        (normalize_stock_code(code),)).fetchall()
    pairs = [(r["disc_date"], r["payload"] or {}) for r in rows]
    close = _close(close_price)
    pbr, pbr_date = _pbr(pairs, close)
    equity, equity_date = _equity_ratio(pairs)
    market_cap, market_cap_date = _market_cap(pairs, close)
    roe, roe_date = _roe(pairs)
    return {
        "pbr": pbr, "pbr_disc_date": pbr_date,
        "equity_ratio": equity, "equity_ratio_disc_date": equity_date,
        "market_cap_m": market_cap,
        "market_cap_disc_date": market_cap_date,
        "roe": roe, "roe_disc_date": roe_date,
    }
