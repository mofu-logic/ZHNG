"""銘柄コードの解決（銘柄名・市場・業種・価格・配当予想、#502）。

銘柄名の正はEDINET書類蓄積の発行者本人の提出（有価証券
届出書・発行登録書・有価証券報告書・確認書・四半期／半期
報告書・臨時報告書・自己株券買付状況報告書・内部統制
報告書とその訂正・追補）の最新の提出者名から法人格
「株式会社」を除いた正式名とし（Issue #631・#633）、
EDINETで引けない銘柄だけ既存stocks →
J-Quants銘柄マスタ（解析用DBに蓄積済み、東証上場銘柄のみ、
無料枠は12週間遅延）→ 相場表由来マスタ（quotation_master、
東証＞名証＞福証＞札証）の略称の順で名前を補う。既存名は
EDINETで引けない場合にJ-Quantsマスタ名で置き換えない。
市場・業種の優先順位は既存stocks → J-Quants銘柄マスタ →
相場表由来マスタで、項目ごとに空でない上位の値を正とし、
空の項目だけ下位で埋める。相場表由来の業種は
INDUSTRY_ALIASES で正式名へ寄せる（取り込み時反映・
夜間反映と揃える）。価格は current_prices（終値のある直近行の
終値、Issue #581）、配当予想はJ-Quants財務サマリーの最新予想
から引く（引けない銘柄は配当キーを入れず空欄で登録できる）。
PBR・自己資本比率・時価総額・ROEはEDINET財務系列の直近年度と
直近終値から一般的な定義で計算し（#585。J-Quants依存は予想系
だけ）、根拠開示日と併せて fields に入れる。fields の配当・指標は登録入口
（候補・マスタ・保有・売買等）が日次スナップショットへ保存する
（fetch_store.save_resolved_snapshot、Issue #577）。webは
APIキーを持たず、外部取得も行わない
（EDINETコードリストの新規取得もしない）。

戻り値は従来の取得経路と同じ (market, name, price, fields) で、
fields のキーは日次スナップショットの列に対応する日本語キーに
「業種」と開示日（配当予想・PBR・自己資本比率・時価総額・ROE）を
加えたもの。業種が引けない場合は「業種」キー自体を入れない。
"""
from app.analysis_db import analysis_db_conn
from app.config import INDUSTRY_ALIASES
from app.db import db as _main_db
from app.edinet_documents import normalize_stock_code
from app.jquants_fins import forecast_inputs, latest_forecast
from app.edinet_indicators import latest_indicators
from app.jquants_master import industry_label, lookup_master, market_label
from app.quotations.labels import (
    QUOTATION_MARKET_PRIORITY,
    quotation_market_label,
)

# 発行者本人の提出とみなす書類種別19種（有価証券届出書030・
# 発行登録書080・有価証券報告書120・確認書135・四半期報告書140・
# 半期報告書160・臨時報告書180・自己株券買付状況報告書220・
# 内部統制報告書235と、それぞれの訂正・追補）。親会社等状況
# 報告書（200/210）・公開買付関係（240〜310）・大量保有報告書
# （350/360）等、提出者が発行者と限らない書類と、列挙に無い
# 種別は正式名の出所に使わない（Issue #633）。
_EDINET_ISSUER_DOC_TYPES = (
    "030", "040", "080", "090", "100",
    "120", "130", "135", "136", "140", "150",
    "160", "170", "180", "190",
    "220", "230", "235", "236")


def _analysis_db():
    return analysis_db_conn()


def _clean(value):
    """空文字・空白だけの値を None に寄せて返す。"""
    value = (value or "").strip()
    return value or None


def _industry(value):
    """業種として使える値だけ返す。

    J-Quantsの業種「その他」（REIT・ETF等の区分）は業種の値では
    ないため空扱いとし、下位（相場表由来の「REIT」「ETF」等）で
    埋める。既存stocksに「その他」が残っている場合も同じ
    （ADR 036: REITは「REIT」、ETF系は「ETF」、他は空欄）。
    """
    value = _clean(value)
    return None if value == "その他" else value


def _quotation_industry(value):
    """相場表由来の業種を INDUSTRY_ALIASES で正式名へ寄せて返す。

    空の値は None（下位で埋める材料が無い）。対応表に無い値は
    そのまま使う（取り込み時反映・夜間反映と揃える）。
    """
    value = _clean(value)
    if value is None:
        return None
    return INDUSTRY_ALIASES.get(value, value)


def stock_info_incomplete(row):
    """既存stocks行の名前・市場・業種に空欄があるか。

    空欄がある行は登録入口で解決して埋める（全入口共通、ADR 025
    Decision 1）。業種「その他」も空扱いとする。
    """
    return (row is None or not _clean(row["name"])
            or not _clean(row["market"])
            or _industry(row["industry"]) is None)


def _first(*values):
    """項目ごとの優先順位: 空でない最初の値を返す。"""
    for value in values:
        if value:
            return value
    return None


def _existing_stock(conn, code):
    return conn.execute(
        "SELECT name, market, industry FROM stocks WHERE code = %s",
        (code,)).fetchone()


def _quotation_row(conn, code):
    """相場表由来マスタを市場間優先（東証＞名証＞福証＞札証）で
    1行に絞って返す。無ければ None。"""
    rows = conn.execute(
        "SELECT market, segment, industry, short_name"
        " FROM quotation_master WHERE code = %s", (code,)).fetchall()
    if not rows:
        return None
    return min(rows, key=lambda r: QUOTATION_MARKET_PRIORITY.get(
        r["market"], len(QUOTATION_MARKET_PRIORITY)))


def _latest_quotation_date(conn):
    row = conn.execute(
        "SELECT MAX(snap_date) AS snap_date FROM quotation_master"
    ).fetchone()
    return row["snap_date"] if row else None


def edinet_formal_name(analysis_conn, code):
    """EDINET蓄積の発行者提出から正式名（法人格除去）を返す。

    蓄積テーブル自体が無い・発行者提出が無い・提出者名が空の
    場合は None（呼び出し側が既存の名前・相場表の略称へ落とす）。
    新規登録の解決と、夜間反映（jquants_apply、Issue #587）で
    共用する。
    """
    exists = analysis_conn.execute(
        "SELECT to_regclass('public.edinet_documents') AS reg"
    ).fetchone()
    if not exists or exists["reg"] is None:
        return None
    row = analysis_conn.execute(
        "SELECT filer_name FROM edinet_documents"
        " WHERE stock_code = %s AND doc_type_code = ANY(%s)"
        " AND filer_name IS NOT NULL AND btrim(filer_name) <> ''"
        " ORDER BY submit_datetime DESC NULLS LAST, doc_id DESC"
        " LIMIT 1",
        (normalize_stock_code(code), list(_EDINET_ISSUER_DOC_TYPES)),
    ).fetchone()
    if row is None:
        return None
    name = row["filer_name"].strip()
    if name.startswith("株式会社"):
        name = name[len("株式会社"):]
    if name.endswith("株式会社"):
        name = name[:-len("株式会社")]
    return _clean(name)


def _not_found_error(code, latest_quotation_date):
    """どこにも無いコードの理由と対処（コード確認・取り込み後の
    再試行）が分かる文。"""
    if latest_quotation_date is not None:
        return RuntimeError(
            f"銘柄コード {code} が見つかりませんでした。既存銘柄・"
            "J-Quants銘柄マスタ・株式相場表（最新取り込み日: "
            f"{latest_quotation_date.isoformat()}）のいずれにも"
            "ありません。銘柄コードを確認し、相場表の取り込み後に"
            "再試行してください")
    return RuntimeError(
        f"銘柄コード {code} が見つかりませんでした。既存銘柄・"
        "J-Quants銘柄マスタに無く、株式相場表がまだ取り込まれて"
        "いません。銘柄コードを確認し、相場表を取り込んだ後に"
        "再試行してください")


def _latest_snapshot(conn, code):
    return conn.execute(
        "SELECT prev_close, open_price,"
        " day_high, day_low, volume FROM daily_snapshots"
        " WHERE code = %s ORDER BY snap_date DESC LIMIT 1",
        (code,)).fetchone()


def _current_price(conn, code):
    """現在値（current_prices＝終値のある直近行の終値、#581）。"""
    row = conn.execute(
        "SELECT price FROM current_prices WHERE code = %s",
        (code,)).fetchone()
    return float(row["price"]) if row is not None else None


def _indicator_fields(analysis_conn, code, price):
    """EDINET財務系列から求めた指標と根拠開示日の fields を作る。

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
    # PERの根拠開示日は予想EPSの開示日で、配当予想の開示日と
    # は別に持つ。計算できない場合も開示日だけ渡し、保存側で
    # 古いPERを空欄へ戻す（Issue #948）。
    fields["PER開示日"] = inputs["disc_date"]
    eps = inputs["eps"]
    if price and eps is not None and float(eps) > 0:
        fields["PER（会社予想）"] = price / float(eps)
    return fields


async def resolve_stock_info(code, *, allow_no_price=False):
    """銘柄コードを解決して (market, name, price, fields) を返す。

    銘柄名はEDINET最新提出者名を正とし、引けない場合だけ
    既存stocks → J-Quants銘柄マスタ → 相場表由来マスタの
    略称で補う。市場・業種は既存stocks → J-Quants銘柄
    マスタ → 相場表由来マスタの優先順位で項目ごとに決める。
    どこにも無い
    コードと、価格が必須なのに相場表の終値が無い場合は理由と
    対処付き RuntimeError（登録入口は502、プレビュー／名前解決は
    404の detail にこの理由を出す）。
    """
    code = code.strip().upper()
    with _analysis_db() as analysis_conn:
        master = lookup_master(analysis_conn, code)
        with _main_db() as main_conn:
            existing = _existing_stock(main_conn, code)
            quotation = _quotation_row(main_conn, code)
            latest_quotation_date = _latest_quotation_date(main_conn)
            snap = _latest_snapshot(main_conn, code)
            price = _current_price(main_conn, code)
        # 名前はEDINET正式名を正とする（#631）。EDINETにだけ
        # あって既存・J-Quants・相場表のどこにも無いコードは
        # 従来どおり見つからない扱いとする（市場が引けない
        # ため。解決可否は仕様で決めていない）。
        name = None
        if existing is not None or master is not None \
                or quotation is not None:
            name = _first(
                edinet_formal_name(analysis_conn, code),
                _clean(existing["name"]) if existing else None,
                _clean(master["name"]) if master else None,
                _clean(quotation["short_name"])
                if quotation is not None else None)
        if name is None:
            raise _not_found_error(code, latest_quotation_date)
        market = _first(
            _clean(existing["market"]) if existing else None,
            market_label(master) if master else None,
            quotation_market_label(
                quotation["market"], _clean(quotation["segment"]))
            if quotation else None)
        industry = _first(
            _industry(existing["industry"]) if existing else None,
            _industry(industry_label(master)) if master else None,
            _quotation_industry(quotation["industry"])
            if quotation else None)
        fields = {}
        if snap is not None:
            # 前日終値・四本値・出来高は最新行の値で、最新行の
            # 終値の有無にかかわらず入れる（前日終値の正は最新
            # スナップショットの prev_close。前日終値代替と価格
            # 妥当性ガードの入力になる、#581）。価格だけは
            # current_prices（終値のある直近行）に寄せる。
            for key, column in (
                    ("前日終値", "prev_close"), ("始値", "open_price"),
                    ("高値", "day_high"), ("安値", "day_low"),
                    ("出来高", "volume")):
                if snap[column] is not None:
                    fields[key] = float(snap[column])
        fields.update(_forecast_fields(analysis_conn, code, price))
    if industry:
        fields["業種"] = industry
    if (price is None or price <= 0) and not allow_no_price:
        raise RuntimeError(
            "株式相場表の終値がまだ取り込まれていないため、"
            "価格を取得できませんでした")
    return market, name, price, fields
