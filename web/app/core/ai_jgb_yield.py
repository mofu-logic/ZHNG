"""日本国債10年利回りの取得（Issue #427、キャッシュは #638）。

取得元は財務省「国債金利情報」の固定CSVのみ。当月分を第一候補とし、
当月分に有効な行が無い場合（月初など）だけ全期間CSVへフォールバック
する。取得自体の失敗ではフォールバックしない。

値は1日1回しか変わらない（前営業日の利回りが翌営業日の午前9時30分頃
に公表される）ため、取得結果と取得日時をファイルに保存し、次の営業日
9時30分（JST）まではファイルの値を参照する。再起動後の相談でも
ファイルを参照する。期限を過ぎたら取り直してファイルを更新し、取得に
失敗したらファイルの値（期限切れでも）を使い、無ければ失敗とする。
キャッシュの読み書き失敗で相談を失敗にしない。
"""
import csv
import io
import json
import logging
import math
import os
import re
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx

from app.timezones import JST
from app.tuning import TUNING

logger = logging.getLogger("stock-app")

CURRENT_MONTH_URL = (
    "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv")
ALL_PERIOD_URL = (
    "https://www.mof.go.jp/jgbs/reference/interest_rate/"
    "data/jgbcm_all.csv")
# 値は tuning.toml が正（Issue #740）。
TIMEOUT_SECONDS = TUNING.jgb_yield.timeout_seconds

# キャッシュファイルの置き場。既定は compose でホスト側 ./cache を
# バインドマウントする /srv/cache 配下（コンテナ再作成で消えない）。
_CACHE_PATH_ENV = "JGB_YIELD_CACHE_PATH"
_DEFAULT_CACHE_PATH = "/srv/cache/jgb-10y-yield.json"
# 公表時刻。これを過ぎると新しい営業日の値に変わる。
_PUBLICATION_TIME = time(9, 30)

# 和暦の元号1年に対応する西暦から1を引いた値。
_ERA_BASE_YEAR = {"S": 1925, "H": 1988, "R": 2018}
_WAREKI_RE = re.compile(r"^([SHR])(\d+)\.(\d+)\.(\d+)$")


def parse_latest_jgb_10y_yield(content):
    """Shift-JIS CSVから最新（基準日が最大）の有効行を返す。

    有効行（10年列が数値の行）が無ければ None。ヘッダに「基準日」
    または「10年」が無い、復号できない等の形式不正は ValueError。
    """
    text = content.decode("shift_jis")
    rows = list(csv.reader(io.StringIO(text)))
    header_index = None
    for index, row in enumerate(rows):
        cells = [cell.strip() for cell in row]
        if "基準日" in cells or "10年" in cells:
            header_index = index
            header = cells
            break
    if header_index is None or "基準日" not in header \
            or "10年" not in header:
        raise ValueError(
            "国債金利情報CSVの形式が不正です"
            "（ヘッダに基準日または10年列がありません）")
    date_column = header.index("基準日")
    yield_column = header.index("10年")
    latest = None
    for row in rows[header_index + 1:]:
        if len(row) <= max(date_column, yield_column):
            continue
        match = _WAREKI_RE.match(row[date_column].strip())
        if match is None:
            continue
        yield_text = row[yield_column].strip()
        if yield_text in ("", "-"):
            continue
        try:
            yield_percent = float(yield_text)
        except ValueError:
            continue
        # float() は nan / inf や下線区切り（1_0）も受理するため、
        # 有限値で下線を含まない表記だけを有効行とする。
        if "_" in yield_text or not math.isfinite(yield_percent):
            continue
        era, year, month, day = match.groups()
        reference_date = date(
            _ERA_BASE_YEAR[era] + int(year), int(month), int(day))
        if latest is None or reference_date > latest["reference_date"]:
            latest = {"reference_date": reference_date,
                      "yield_percent": yield_percent}
    return latest


def _fetch_csv(url):
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS,
                          follow_redirects=False) as client:
            response = client.get(
                url, headers={"User-Agent": "stock-app-ai-tool/1.0"})
    except httpx.HTTPError as e:
        raise RuntimeError(str(e) or e.__class__.__name__) from e
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}")
    return response.content


def _is_publication_day(d):
    """公表のある日か（平日、年末年始の固定休業を除く）。

    祝日カレンダー（DB）には依存しない。平日の祝日は期限が実際の
    公表より早く切れるだけで、取り直しても同じ値が返る。逆に実際の
    公表時刻を過ぎて古い値を保持することはない。
    """
    if d.weekday() >= 5:
        return False
    return not ((d.month == 12 and d.day == 31)
                or (d.month == 1 and d.day <= 3))


def _cache_expires_at(fetched_at):
    """取得日時に対する期限（次の営業日9時30分 JST）を返す。

    取得が営業日9時30分より前なら、その日の9時30分が期限になる
    （公表で値が変わるため）。
    """
    day = fetched_at.date()
    while True:
        expires = datetime.combine(day, _PUBLICATION_TIME, tzinfo=JST)
        if _is_publication_day(day) and expires > fetched_at:
            return expires
        day += timedelta(days=1)


def _cache_path():
    return Path(os.environ.get(_CACHE_PATH_ENV) or _DEFAULT_CACHE_PATH)


def _read_cache():
    """キャッシュを (結果dict, 取得日時) で返す。無効なら None。

    ファイルが無い・壊れている・形が違う場合は、無いものとして扱う
    （取得し直せば上書きされる）。
    """
    try:
        saved = json.loads(_cache_path().read_text(encoding="utf-8"))
        result = {
            "reference_date": date.fromisoformat(saved["reference_date"]),
            "yield_percent": float(saved["yield_percent"]),
            "source_url": str(saved["source_url"]),
            "fallback": bool(saved["fallback"]),
        }
        fetched_at = datetime.fromisoformat(saved["fetched_at"])
        if fetched_at.tzinfo is None or not math.isfinite(
                result["yield_percent"]):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return result, fetched_at


def read_cached_jgb_10y_yield():
    """保存済みキャッシュを (結果dict, 取得日時) で返す。

    無い・壊れている場合は None。取得には行かない（表示側が
    最終成功として参照するための読み口。Issue #640）。
    """
    return _read_cache()


def _write_cache(result, fetched_at):
    """キャッシュを書く。失敗しても相談を失敗にしない（記録だけ）。"""
    path = _cache_path()
    payload = json.dumps({
        "reference_date": result["reference_date"].isoformat(),
        "yield_percent": result["yield_percent"],
        "source_url": result["source_url"],
        "fallback": result["fallback"],
        "fetched_at": fetched_at.isoformat(),
    }, ensure_ascii=False)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 書きかけを他プロセスに読ませないよう、一時ファイルから置換
        # する。一時ファイル名は同時書き込みで衝突しないよう分ける。
        tmp_path = path.with_name(
            f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        tmp_path.replace(path)
    except OSError:
        logger.warning("国債金利情報キャッシュの書き込みに失敗: %s", path,
                       exc_info=True)


def _fetch_latest_uncached():
    for url, fallback in ((CURRENT_MONTH_URL, False),
                          (ALL_PERIOD_URL, True)):
        parsed = parse_latest_jgb_10y_yield(_fetch_csv(url))
        if parsed is not None:
            return {**parsed, "source_url": url, "fallback": fallback}
    raise RuntimeError("有効な国債金利情報のデータがありません")


def fetch_latest_jgb_10y_yield(now=None):
    """最新値を dict で返す。失敗時は例外（理由付き）を送出する。

    返却: reference_date（date）・yield_percent（float）・
    source_url（実際に取得したURL）・fallback（全期間CSVか）。
    次の営業日9時30分まではファイル保存キャッシュを参照し、期限を
    過ぎたら取り直す。取得失敗時はキャッシュがあればそれを使い、
    無ければ例外を送出する。now はテスト用の時刻注入。
    """
    now = now or datetime.now(JST)
    cached = _read_cache()
    # 取得日時が未来のキャッシュ（時計ずれ・手書き）は期限内とみなさず
    # 取り直す。取得に失敗した場合の控えとしては使う。
    if cached is not None and cached[1] <= now < _cache_expires_at(cached[1]):
        return cached[0]
    try:
        result = _fetch_latest_uncached()
    except Exception:
        if cached is None:
            raise
        logger.warning(
            "国債金利情報の取得に失敗したためキャッシュを使う"
            "（基準日 %s）", cached[0]["reference_date"], exc_info=True)
        return cached[0]
    _write_cache(result, now)
    return result
