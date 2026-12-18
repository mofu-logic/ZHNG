"""銘柄コードの解決（銘柄名・市場・業種・価格・配当予想、#502）。

銘柄名・市場・業種はJ-Quants銘柄マスタ（解析用DBに蓄積済み、
東証上場銘柄のみ、無料枠は12週間遅延）、価格は株式相場表
取り込み済みの最新終値、配当予想はJ-Quants財務サマリーの最新
予想から引く。PBR・自己資本比率・時価総額は同じ財務サマリーと
最新終値から計算し、ROEは財務サマリーの通期ROE項目そのものを
使って、項目ごとの開示日と併せて fields に入れる。fields の
指標をスナップショットへ保存するのは購入候補登録のみで、保有・
マスタ・売買の登録経路は解決結果のうち業種だけを使い、指標は
保存しない（夜間バッチ／手動更新の反映で入る）。
webはAPIキーを持たず、外部取得も行わない。

戻り値は従来の取得経路と同じ (market, name, price, fields) で、
fields のキーは日次スナップショットの列に対応する日本語キーに
「業種」と開示日（配当予想・PBR・自己資本比率・時価総額・ROE）を
加えたもの。
"""
from app.analysis_db import analysis_db_conn
from app.db import db as _main_db
from app.jquants_fins import forecast_inputs, latest_forecast
from app.jquants_indicators import latest_indicators
from app.jquants_master import industry_label, lookup_master, market_label


def _analysis_db():
    return analysis_db_conn()


def _latest_snapshot(code):
    with _main_db() as conn:
        return conn.execute(
            "SELECT snap_date, close_price, prev_close, open_price,"
            " day_high, day_low, volume FROM daily_snapshots"
            " WHERE code = %s ORDER BY snap_date DESC LIMIT 1",
            (code,)).fetchone()


def _indicator_fields(analysis_conn, code, price):
    """財務サマリーから求めた指標（ROEは項目そのもの）と開示日の fields を作る。

    計算できない項目はキー自体を入れない（保存側はNULLになる）。
    """
    indicators = latest_indicators(analysis_conn, code, price)
    fields = {}
    for key, value_key, date_key in (
            ("PBR（実績）", "pbr", "pbr_disc_date"),
            ("自己資本比率（実績）", "equity_ratio",
             "equity_ratio_disc_date"),
            ("時価総額", "market_cap_m", "market_cap_disc_date"),
            ("ROE（実績）", "roe", "roe_disc_date")):
        if indicators[value_key] is not None:
            fields[key] = indicators[value_key]
            fields[key.replace("（実績）", "") + "開示日"] = \
                indicators[date_key]
    return fields


def _forecast_fields(analysis_conn, code, price):
    """最新予想から配当・利回り・PER等の fields を作る。"""
    fields = _indicator_fields(analysis_conn, code, price)
    row = latest_forecast(analysis_conn, code)
    if row is None:
        return fields
    inputs = forecast_inputs(row)
    dividend = inputs["dividend_annual"]
    if dividend is not None:
        dividend = float(dividend)
        fields["1株配当（会社予想）"] = dividend
        fields["配当予想開示日"] = inputs["dividend_disc_date"]
        if price:
            fields["配当利回り（会社予想）"] = dividend / price * 100
    eps = inputs["eps"]
    if price and eps is not None and float(eps) > 0:
        fields["PER（会社予想）"] = price / float(eps)
    return fields


async def fetch_one_quote(code, *, allow_no_price=False):
    """銘柄コードを解決して (market, name, price, fields) を返す。

    マスタに無いコード（東証以外のみ・上場直後など）と、価格が
    必須なのに相場表の終値が無い場合は理由付き RuntimeError。
    """
    code = code.strip().upper()
    with _analysis_db() as analysis_conn:
        master = lookup_master(analysis_conn, code)
        if master is None:
            raise RuntimeError(
                "J-Quants銘柄マスタ（東証上場銘柄、無料枠は12週間"
                "遅延）にこの銘柄コードがありません。東証以外のみの"
                "銘柄や上場直後の銘柄は登録できません")
        snap = _latest_snapshot(code)
        price = None
        fields = {}
        if snap is not None and snap["close_price"] is not None:
            price = float(snap["close_price"])
            for key, column in (
                    ("前日終値", "prev_close"), ("始値", "open_price"),
                    ("高値", "day_high"), ("安値", "day_low"),
                    ("出来高", "volume")):
                if snap[column] is not None:
                    fields[key] = float(snap[column])
        fields.update(_forecast_fields(analysis_conn, code, price))
    industry = industry_label(master)
    if industry:
        fields["業種"] = industry
    if (price is None or price <= 0) and not allow_no_price:
        raise RuntimeError(
            "株式相場表の終値がまだ取り込まれていないため、"
            "価格を取得できませんでした")
    return market_label(master), master["name"], price, fields
