"""J-Quants財務サマリーの解析・スキーマ・最新予想の参照（Issue #487）。

J-Quants API v2 の /fins/summary を開示日単位で全銘柄分蓄積し、
AI相談へ最新予想を供給するための形を持つ。取得（HTTP）と常駐
ループは jquants_fetch.py、web側の読み取り入口は
core/ai_jquants_forecast.py。

無料枠は過去2年・12週間遅延のため、取得できる開示日は当日の
84日前までで、初回はそこから2年分をさかのぼって埋める。実績は
EDINETを正とし、ここでは予想（当期予想・翌期予想）だけを文脈へ
出す。配当予想は当面Yahoo取得値を正とし、J-Quantsの値は開示日
付きの参考として明示する。

切り出す予想項目は連結の予想列のみで、単体のみ開示（FNCSales等）
の扱いは判断待ちのため対象外とする（記録のみ、未対応）。

保存は開示単位（DiscNo）で冪等にし、修正開示も別行として残す。
応答の全項目は payload（jsonb）にそのまま保持し、予想の主要項目
だけを列に切り出す（将来の利用で項目が増えても再取得が要らない
ようにするため）。
"""

import json
from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation

from app.edinet_documents import normalize_stock_code

FINS_SUMMARY_URL = "https://api.jquants.com/v2/fins/summary"
# 専用枠60回/分の半分程度（30回/分）に収める間隔。
DEFAULT_INTERVAL_SECONDS = 2.0
DELAY_DAYS = 84  # 無料枠の12週間遅延
BACKFILL_YEARS = 2

# (列名, API項目名) 予想の主要項目。金額は円、EPS・配当は1株あたり円。
_FORECAST_FIELDS = (
    ("f_sales", "FSales"), ("f_op", "FOP"), ("f_np", "FNP"),
    ("f_eps", "FEPS"), ("f_div_ann", "FDivAnn"), ("f_div_fy", "FDivFY"),
    ("nx_f_sales", "NxFSales"), ("nx_f_op", "NxFOP"),
    ("nx_f_np", "NxFNp"), ("nx_f_eps", "NxFEPS"),
    ("nx_f_div_ann", "NxFDivAnn"), ("nx_f_div_fy", "NxFDivFY"),
)

# 公式仕様の翌期純利益だけ NxFNp と不規則（当期は FNP）。旧表記
# NxFNP のみのペイロードも受け入れるため、別名として読む。
_FIELD_ALIASES = {"NxFNp": ("NxFNP",)}

_COLUMNS = (
    "disc_no", "code", "stock_code", "disc_date", "disc_time",
    "doc_type", "cur_per_type", "cur_fy_start", "cur_fy_end",
    "nxt_fy_start", "nxt_fy_end",
) + tuple(name for name, _ in _FORECAST_FIELDS) + ("payload",)

_UPSERT_SQL = (
    f"INSERT INTO jquants_fins_summary({', '.join(_COLUMNS)})"
    f" VALUES ({', '.join(['%s'] * len(_COLUMNS))})"
    " ON CONFLICT(disc_no) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS[1:])
    + ", fetched_at = now()"
)


def available_to(today):
    """無料枠で取得できる最新の開示日（当日の12週間前）。"""
    return today - timedelta(days=DELAY_DAYS)


def backfill_from(day):
    """初回埋めの最古日（day の2年前の同日。2月29日は2月28日）。"""
    try:
        return day.replace(year=day.year - BACKFILL_YEARS)
    except ValueError:
        return day.replace(year=day.year - BACKFILL_YEARS, day=28)


def _parse_date(value):
    if not value:
        return None
    return date.fromisoformat(str(value))


def _parse_time(value):
    if not value:
        return None
    return time.fromisoformat(str(value))


def _parse_number(value, field):
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{field} が数値ではありません")
    if not number.is_finite():
        raise ValueError(f"{field} が数値ではありません")
    return number


def parse_fins_payload(payload):
    """財務サマリー応答を蓄積用dictのリストへ変換する。

    形式が不正な場合は理由付き ValueError。空文字の項目は None。
    銘柄コードは5桁形式（例 99990）で返るため、銘柄コード（4桁
    英数字）へ正規化した列も持つ。
    """
    if not isinstance(payload, dict) \
            or not isinstance(payload.get("data"), list):
        raise ValueError("J-Quants APIの応答に財務サマリー（data）が"
                         "ありません")
    rows = []
    for item in payload["data"]:
        if not isinstance(item, dict) or not item.get("DiscNo") \
                or not item.get("Code"):
            raise ValueError("DiscNo／Codeのない開示が含まれています")
        try:
            row = {
                "disc_no": str(item["DiscNo"]),
                "code": str(item["Code"]),
                "stock_code": normalize_stock_code(item["Code"]),
                "disc_date": _parse_date(item.get("DiscDate")),
                "disc_time": _parse_time(item.get("DiscTime")),
                "doc_type": item.get("DocType"),
                "cur_per_type": item.get("CurPerType"),
                "cur_fy_start": _parse_date(item.get("CurFYSt")),
                "cur_fy_end": _parse_date(item.get("CurFYEn")),
                "nxt_fy_start": _parse_date(item.get("NxtFYSt")),
                "nxt_fy_end": _parse_date(item.get("NxtFYEn")),
                "payload": item,
            }
        except ValueError as e:
            raise ValueError(f"開示の日付・時刻が不正です（{e}）")
        if row["disc_date"] is None:
            raise ValueError("DiscDateのない開示が含まれています")
        for column, field in _FORECAST_FIELDS:
            value = item.get(field)
            if value is None or value == "":
                for alias in _FIELD_ALIASES.get(field, ()):
                    value = item.get(alias)
                    if value is not None and value != "":
                        break
            row[column] = _parse_number(value, field)
        rows.append(row)
    return rows


def ensure_jquants_schema(conn):
    """解析用DBのJ-Quants用テーブルを冪等に作成する。"""
    forecast_columns = ", ".join(
        f"{name} numeric" for name, _ in _FORECAST_FIELDS)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jquants_fins_summary ("
        " disc_no text PRIMARY KEY,"
        " code text NOT NULL,"
        " stock_code text,"
        " disc_date date NOT NULL,"
        " disc_time time,"
        " doc_type text,"
        " cur_per_type text,"
        " cur_fy_start date,"
        " cur_fy_end date,"
        " nxt_fy_start date,"
        " nxt_fy_end date,"
        f" {forecast_columns},"
        " payload jsonb NOT NULL,"
        " fetched_at timestamptz NOT NULL DEFAULT now()"
        ")")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS jquants_fins_summary_stock_code_idx"
        " ON jquants_fins_summary(stock_code, disc_date DESC)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jquants_fetch_progress ("
        " id integer PRIMARY KEY,"
        " latest_fetched_date date,"
        " backfill_next_date date,"
        " backfill_from_date date,"
        " updated_at timestamptz"
        ")")


def store_rows(conn, rows):
    """開示単位で冪等に蓄積する（修正開示は別行として残る）。"""
    for row in rows:
        values = [row[c] for c in _COLUMNS]
        values[-1] = json.dumps(row["payload"], ensure_ascii=False)
        conn.execute(_UPSERT_SQL, values)


_EARNINGS_COLUMNS = (
    "f_sales", "f_op", "f_np", "f_eps",
    "nx_f_sales", "nx_f_op", "nx_f_np", "nx_f_eps")
_DIVIDEND_COLUMNS = (
    "f_div_ann", "f_div_fy", "nx_f_div_ann", "nx_f_div_fy")


def _latest_row(conn, stock_code, columns):
    condition = " OR ".join(f"{c} IS NOT NULL" for c in columns)
    return conn.execute(
        f"SELECT {', '.join(_COLUMNS[:-1])} FROM jquants_fins_summary"
        f" WHERE stock_code = %s AND ({condition})"
        " ORDER BY disc_date DESC, disc_time DESC NULLS LAST,"
        " disc_no DESC LIMIT 1",
        (stock_code,)).fetchone()


def _display_prefix(row):
    """表示する予想の列接頭辞（当期 f／翌期 nx_f）を決める。

    業績予想がある側を優先し、配当予想だけの開示では配当がある側を
    その期間として出す。
    """
    if any(row.get(c) is not None for c in
           ("f_sales", "f_op", "f_np", "f_eps")):
        return "f"
    if any(row.get(c) is not None for c in
           ("nx_f_sales", "nx_f_op", "nx_f_np", "nx_f_eps")):
        return "nx_f"
    if row.get("f_div_ann") is not None or row.get("f_div_fy") is not None:
        return "f"
    return "nx_f"


def _period(row, prefix):
    """列接頭辞に対応する会計期間（開始日, 終了日）。"""
    if prefix == "f":
        return row.get("cur_fy_start"), row.get("cur_fy_end")
    return row.get("nxt_fy_start"), row.get("nxt_fy_end")


def _latest_dividend_for_period(conn, stock_code, period, after):
    """表示期間と会計期間が一致する最新の配当予想開示を返す。

    配当修正開示では同じ期間が「当期」として現れることがあるため、
    当期列・翌期列のどちらにあっても期間の日付で対応付ける。
    after（業績予想開示の (disc_date, disc_no)）より新しいものだけ。
    """
    return conn.execute(
        f"SELECT {', '.join(_COLUMNS[:-1])} FROM jquants_fins_summary"
        " WHERE stock_code = %s AND (disc_date, disc_no) > (%s, %s)"
        " AND ((cur_fy_start = %s AND cur_fy_end = %s"
        "       AND (f_div_ann IS NOT NULL OR f_div_fy IS NOT NULL))"
        "      OR (nxt_fy_start = %s AND nxt_fy_end = %s"
        "       AND (nx_f_div_ann IS NOT NULL"
        "            OR nx_f_div_fy IS NOT NULL)))"
        " ORDER BY disc_date DESC, disc_time DESC NULLS LAST,"
        " disc_no DESC LIMIT 1",
        (stock_code, after[0], after[1],
         period[0], period[1], period[0], period[1])).fetchone()


def _dividend_source_prefix(dividend, period):
    """配当開示の中で表示期間に一致し値のある側の接頭辞。"""
    for prefix in ("f", "nx_f"):
        if _period(dividend, prefix) == period and (
                dividend.get(prefix + "_div_ann") is not None
                or dividend.get(prefix + "_div_fy") is not None):
            return prefix
    return None


def latest_forecast(conn, code):
    """銘柄の最新予想を返す。無ければ None。

    業績予想を持つ開示のうち開示日が最も新しいものを正とする。
    表示する業績予想と同じ会計期間の配当予想を持つ開示がそれより
    新しい場合は、配当予想だけをその開示の値に差し替え、配当予想
    の開示日を併せて返す。期間の違う配当予想は混ぜない。
    """
    stock_code = normalize_stock_code(code)
    row = _latest_row(conn, stock_code, _EARNINGS_COLUMNS)
    if row is None:
        row = _latest_row(conn, stock_code, _DIVIDEND_COLUMNS)
        if row is None:
            return None
        result = dict(row)
        result["dividend_disc_date"] = result["disc_date"]
        return result
    result = dict(row)
    result["dividend_disc_date"] = result["disc_date"]
    prefix = _display_prefix(result)
    period = _period(result, prefix)
    after = (result["disc_date"], result["disc_no"])
    if period[0] is not None and period[1] is not None:
        dividend = _latest_dividend_for_period(
            conn, stock_code, period, after)
        source = (_dividend_source_prefix(dividend, period)
                  if dividend is not None else None)
    else:
        # 期間の日付が欠ける開示では対応付けできないため、従来どおり
        # 同じ側（当期／翌期）の配当列だけを新しい開示から取る。
        dividend = _latest_row(conn, stock_code, _DIVIDEND_COLUMNS)
        if dividend is not None and (
                dividend["disc_date"], dividend["disc_no"]) <= after:
            dividend = None
        source = prefix if dividend is not None and (
            dividend.get(prefix + "_div_ann") is not None
            or dividend.get(prefix + "_div_fy") is not None) else None
    if dividend is not None and source is not None:
        result[prefix + "_div_ann"] = dividend[source + "_div_ann"]
        result[prefix + "_div_fy"] = dividend[source + "_div_fy"]
        result["dividend_disc_date"] = dividend["disc_date"]
    return result


def _fmt_million_yen(value):
    """円単位の金額を百万円で表示する。"""
    if value is None:
        return "未開示"
    million = (Decimal(value) / Decimal(1_000_000)).quantize(Decimal("1"))
    return f"{million:,}百万円"


def _fmt_yen(value):
    if value is None:
        return "未開示"
    return f"{Decimal(value):,}円"


def _period_text(start, end):
    if start and end:
        return f"{start.isoformat()}〜{end.isoformat()}"
    return "不明"


def format_forecast_text(row):
    """最新予想をモデル向け文字列にする純粋関数。

    予想であること、開示日、12週間遅延、配当予想はYahoo取得値が
    正でこちらは参考であることを明示し、過去の事実（実績）と
    混同しない形にする。当期予想が無く翌期予想だけがある開示
    （本決算など）では翌期予想として出す。配当予想の列は表示する
    期間の側から選ぶ（latest_forecast が期間で対応付けて差し替え済み）。
    """
    prefix = _display_prefix(row)
    label = "当期予想" if prefix == "f" else "翌期予想"
    period = _period_text(*_period(row, prefix))
    dividend_date = row.get("dividend_disc_date") or row["disc_date"]
    lines = [
        f"会社予想（{label}、対象期間: {period}、"
        f"開示日: {row['disc_date'].isoformat()}）",
        f"売上高予想: {_fmt_million_yen(row.get(prefix + '_sales'))}",
        f"営業利益予想: {_fmt_million_yen(row.get(prefix + '_op'))}",
        f"純利益予想: {_fmt_million_yen(row.get(prefix + '_np'))}",
        f"EPS予想: {_fmt_yen(row.get(prefix + '_eps'))}",
        f"年間配当予想（参考）: {_fmt_yen(row.get(prefix + '_div_ann'))}"
        f"（期末配当予想: {_fmt_yen(row.get(prefix + '_div_fy'))}、"
        f"配当予想の開示日: {dividend_date.isoformat()}）",
        "注記: 上記は会社予想であり実績ではない。出典はJ-Quants"
        "（無料枠は12週間遅延のため、開示日から12週間以内の修正開示"
        "は未反映の可能性がある）。配当予想の正はYahoo取得値"
        "（配当・優待の事実の節）で、こちらの配当予想は開示日付きの"
        "参考である。実績は開示書類の財務系列（EDINET）を正とする。",
    ]
    return "\n".join(lines)


def forecast_inputs(row):
    """最新予想の行を表示期間の構造化予想へ変換する（Issue #489）。

    計算済み指標の入力用で、表示する期間（当期／翌期）の選択は
    format_forecast_text と同じ _display_prefix に従う。金額は円、
    EPS・配当は1株あたり円のまま返す（未開示は None）。
    """
    prefix = _display_prefix(row)
    start, end = _period(row, prefix)
    return {
        "label": "当期予想" if prefix == "f" else "翌期予想",
        "period_start": start,
        "period_end": end,
        "disc_date": row.get("disc_date"),
        "dividend_disc_date": row.get("dividend_disc_date")
        or row.get("disc_date"),
        "sales": row.get(prefix + "_sales"),
        "operating_income": row.get(prefix + "_op"),
        "net_income": row.get(prefix + "_np"),
        "eps": row.get(prefix + "_eps"),
        "dividend_annual": row.get(prefix + "_div_ann"),
    }
