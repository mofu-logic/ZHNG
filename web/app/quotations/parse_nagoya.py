"""名証の相場表解析。

2段組み。コードは末尾0付き5文字で、通常の4文字へ正規化する。
四本値＋前日比＋売買高（千株、§は1株単位）。売買なしは最終気配
だけが載る（ｹ／ｳ／ｶ付き、価格単独、価格＋§、記号＋価格＋§）。
最終気配の記号はｹ（気配）・ｳ（売り気配）・ｶ（買い気配）の
3種で、東証・福証・札証側の扱いにそろえる（Issue #862）。
見出しの状態が列をまたぐため、ページごとに左列→右列の順で
処理する。
"""
import re
import unicodedata
from dataclasses import replace

from app.quotations.parse_common import (
    INDUSTRIES, QuotationRow, _HeadingState, _NUMBER_RE, _num,
    normalize_industry,
)

# コードの直後は1〜3文字の空白＋銘柄名（マーカー含む）。最終気配の
# 価格も5桁になりうるが、その後ろは大きな空白＋次のコードか行末で
# あるため、この形ではコードと誤認しない。
_NSE_CODE_RE = re.compile(
    r"(?<![0-9A-Z])([0-9]{3}[0-9A-Z]0)[ ]{1,3}(?=[^\s0-9])")
_NSE_ITEM_RE = re.compile(
    r"(?<![0-9A-Z])[0-9]{3}[0-9A-Z]0[ ]{1,3}(?=[^\s0-9])"
    r"|【[^】]*】|＜[^＞]*＞|監理銘柄（[^）]*）|整理銘柄|特別注意銘柄")
# 右列の開始位置（表示幅）。実ファイルと合成形式の両方で左列の
# 項目はこれより左、右列の項目はこれより右に始まる
_NSE_RIGHT_COL = 63
# 最終気配の記号（ｹ＝気配、ｳ＝売り気配、ｶ＝買い気配）
_FINAL_QUOTE_MARKS = ("ｹ", "ｳ", "ｶ")


def _disp_width(text):
    return sum(
        2 if unicodedata.east_asian_width(c) in "WF" else 1
        for c in text)


def _nse_tail(segment):
    tokens = segment.split()
    for i, token in enumerate(tokens):
        if token.startswith(("＜", "【")):
            tokens = tokens[:i]
            break
    for i, token in enumerate(tokens):
        if _NUMBER_RE.match(token) or token in _FINAL_QUOTE_MARKS + ("§",):
            return tokens[i:]
    return []


def _nse_name(segment):
    name = []
    for token in segment.split():
        if token.startswith(("＜", "【")) or _NUMBER_RE.match(token) \
                or token in _FINAL_QUOTE_MARKS + ("§",):
            break
        name.append(token)
    # 売買単位記号（Ａ＝1株等）と貸借・信用の記号（●○）を除く
    return re.sub(r"^[A-C]?[●○◎△□◇＃]", "", " ".join(name))


def _nse_row(code5, segment):
    code = code5[:-1]  # 末尾0を落として4文字へ正規化
    tail = _nse_tail(segment)
    # 末尾の注記（監理銘柄など）は価格ではないため落とす
    while tail and not (
        _NUMBER_RE.match(tail[-1])
        or tail[-1] in _FINAL_QUOTE_MARKS + ("§",)
    ):
        tail = tail[:-1]
    if len(tail) == 1 \
            or (len(tail) == 2 and tail[0] in _FINAL_QUOTE_MARKS) \
            or (len(tail) == 2 and tail[1] == "§"
                and _NUMBER_RE.match(tail[0])) \
            or (len(tail) == 3 and tail[0] in _FINAL_QUOTE_MARKS
                and _NUMBER_RE.match(tail[1]) and tail[2] == "§"):
        # 最終気配だけ＝売買なし（売買高欄に§だけが残り数量が空欄の
        # 形と、記号＋価格＋§の形を含む。§は1株単位の記号で
        # 保持しない）。気配値は終値にしない
        return QuotationRow(code, None, None, None, None, None, 0, False)
    if len(tail) not in (5, 6, 7, 8):
        raise ValueError(f"名証の相場表の行形式が想定外です: {code5} {tail}")
    open_, high, low, close = (_num(t) for t in tail[:4])
    rest = tail[4:]
    net = 0.0
    if rest and re.match(r"^[+-][\d,]+(?:\.\d+)?$", rest[0]):
        net = _num(rest[0])
        rest = rest[1:]
    if rest[:1] and rest[0] in _FINAL_QUOTE_MARKS:
        rest = rest[2:]  # 最終気配は使わない
    shares = False
    if rest[:1] == ["§"]:
        shares = True
        rest = rest[1:]
    if len(rest) != 1 or not _NUMBER_RE.match(rest[0]):
        raise ValueError(f"名証の売買高の形式が想定外です: {code5} {tail}")
    volume = _num(rest[0])
    volume = int(volume) if shares else round(volume * 1000)
    return QuotationRow(
        code=code, open=open_, high=high, low=low, close=close,
        prev_close=close - net, volume=volume, traded=True,
    )


def _nse_heading(text):
    """名証の見出し項目を (kind, value) にする。想定外は例外。"""
    key = re.sub(r"\s+", "", text)
    segments = {"【プレミア市場】": "プレミア", "【メイン市場】": "メイン",
                "【ネクスト市場】": "ネクスト"}
    if key in segments:
        return "segment", segments[key]
    if key == "【証券投資信託受益証券】":
        return "category", "証券投資信託受益証券"
    if key.startswith("＜") and key.endswith("＞"):
        industry = normalize_industry(key[1:-1])
        if industry in INDUSTRIES:
            return "industry", industry
    if key.startswith("監理銘柄") or key in ("整理銘柄", "特別注意銘柄"):
        return "special", key
    raise ValueError(f"名証の相場表の見出しが想定外です: {text}")


def _parse_nagoya(text):
    state = _HeadingState("名証")
    rows = []
    seen = set()
    page = ([], [])  # (左列の項目, 右列の項目)
    started = False

    def flush():
        for items in page:
            for item in items:
                if item[0] == "heading":
                    state.apply(*_nse_heading(item[1]))
                    continue
                row = _nse_row(item[1], item[2])
                if row.code in seen:
                    raise ValueError(
                        f"銘柄コードが重複しています: {row.code}")
                seen.add(row.code)
                rows.append(replace(row, **state.meta(_nse_name(item[2]))))
        page[0].clear()
        page[1].clear()

    for line in text.splitlines():
        if "N-NET" in line or line.startswith("債券"):
            flush()
            break  # 立会外・債券以降は対象外
        footer = re.search(r"株券(\d+)/(\d+)ページ", line)
        if footer:
            flush()
            if footer.group(1) == footer.group(2):
                break  # 株券の最終ページまで読んだ
            continue
        if "名古屋証券取引所日報" in line:
            continue
        if "コード" in line and "売買高" in line:
            started = True
            continue
        items = list(_NSE_ITEM_RE.finditer(line))
        if not items:
            key = re.sub(r"\s+", "", line)
            if started and key and set(key) - set("円千株"):
                raise ValueError(
                    f"名証の相場表の行が想定外です: {line.strip()[:80]}")
            continue
        for i, m in enumerate(items):
            column = 1 if _disp_width(line[:m.start()]) >= _NSE_RIGHT_COL \
                else 0
            code_match = _NSE_CODE_RE.match(line, m.start())
            if code_match:
                end = items[i + 1].start() if i + 1 < len(items) \
                    else len(line)
                page[column].append(
                    ("row", code_match.group(1), line[m.end():end]))
            else:
                page[column].append(("heading", m.group(0)))
    else:
        flush()
    return rows
