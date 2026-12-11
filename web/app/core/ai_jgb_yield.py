"""日本国債10年利回りの取得（Issue #427）。

取得元は財務省「国債金利情報」の固定CSVのみ。当月分を第一候補とし、
当月分に有効な行が無い場合（月初など）だけ全期間CSVへフォールバック
する。取得自体の失敗ではフォールバックしない。キャッシュはしない。
"""
import csv
import io
import math
import re
from datetime import date

import httpx

CURRENT_MONTH_URL = (
    "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv")
ALL_PERIOD_URL = (
    "https://www.mof.go.jp/jgbs/reference/interest_rate/"
    "data/jgbcm_all.csv")
TIMEOUT_SECONDS = 30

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


def fetch_latest_jgb_10y_yield():
    """最新値を dict で返す。失敗時は例外（理由付き）を送出する。

    返却: reference_date（date）・yield_percent（float）・
    source_url（実際に取得したURL）・fallback（全期間CSVか）。
    """
    for url, fallback in ((CURRENT_MONTH_URL, False),
                          (ALL_PERIOD_URL, True)):
        parsed = parse_latest_jgb_10y_yield(_fetch_csv(url))
        if parsed is not None:
            return {**parsed, "source_url": url, "fallback": fallback}
    raise RuntimeError("有効な国債金利情報のデータがありません")
