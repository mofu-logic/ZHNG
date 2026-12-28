"""セッション形式の相場表解析（東証・福証・札証）。

午前・午後それぞれ四本値を持つ形式。東証は第1部「立会市場普通
取引」だけを対象にし（後段の当日決済・発行日決済・立会外にも
同じコードが現れるため、ページ番号 2- 以降で打ち切る）、売買高は
千株単位。福証・札証は最終約定年月日の列が1つ増え、売買高は
株単位で、「－」ではなく半角ハイフンで出る。当日決済取引以降は
対象外として打ち切る。売買なし行は表形式で出ることがある。
"""
import re
import unicodedata
from dataclasses import replace

from app.quotations.parse_common import (
    INDUSTRIES, QuotationRow, _DATE_RE, _HeadingState, _NUMBER_RE,
    _num, normalize_industry,
)

_CODE_RE = re.compile(r"^\s*([0-9]{3}[0-9A-Z])\s++(.*)$")
_TABLE_CODE_RE = re.compile(r"^\|\s*([0-9]{3}[0-9A-Z])\s*\|")
_DASHES = {"－", "-", "―"}
_JAPANESE_RE = re.compile(r"[ぁ-んァ-ヶ一-龥]")


def _session(tokens):
    """午前・午後いずれかの四本値。全て「－」なら None。"""
    if all(t in _DASHES for t in tokens):
        return None
    if any(t in _DASHES or not _NUMBER_RE.match(t) for t in tokens):
        raise ValueError(f"四本値の形式が想定外です: {tokens}")
    return tuple(_num(t) for t in tokens)


def _row_from_sessions(code, am, pm, net_token, volume):
    sessions = [s for s in (am, pm) if s is not None]
    if not sessions:
        return QuotationRow(code, None, None, None, None, None, 0, False)
    close = (pm or am)[3]
    prev_close = None
    if net_token not in _DASHES:
        if not _NUMBER_RE.match(net_token):
            raise ValueError(f"前日比の形式が想定外です: {net_token}")
        prev_close = close - _num(net_token)
    return QuotationRow(
        code=code,
        open=sessions[0][0],
        high=max(s[1] for s in sessions),
        low=min(s[2] for s in sessions),
        close=close,
        prev_close=prev_close,
        volume=volume,
        traded=True,
    )


def _is_no_trade_table_row(line):
    """表形式の行が売買なし行かどうか。数値の価格セルがあれば
    想定外の形式として例外にする（実ファイルでは表形式は
    売買なし行だけだった）。銘柄名セルを返す。"""
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    for cell in cells[2:]:
        if not cell or all(t in _DASHES for t in cell.split()):
            continue
        if re.match(r"^[ｳｶ][\d,]+(?:\.\d+)?$", cell):
            continue  # 最終気配
        if re.match(r"^\(\d{2}\.\d{2}\.\d{2}\)$", cell):
            continue  # 最終約定年月日
        if not _NUMBER_RE.match(cell):
            continue  # 銘柄名・売買単位のはみ出しセル
        raise ValueError(f"表形式の行に価格セルがあります: {line[:80]}")
    return cells[1] if len(cells) > 1 else ""


def _strip_unit(text):
    """銘柄名の前にあるマーカーと売買単位を除く。"""
    text = re.sub(r"^[#D]\s+", "", text.strip())
    return re.sub(r"^[\d,]+(?:\s+|(?=[^\d\s]))", "", text)


# 見出しの対応表。キーは空白除去＋全角英字を半角化した形で、
# 英語の副見出しが同じ行に続く場合は前方一致で受ける。残余に
# 日本語があれば未知のサブカテゴリとして受け付けない（業種見出し
# と同じ検証。想定外見出しは取り込み失敗として表面化させる）。
# 先頭2件は実ファイル（東証2026-12-17分）の注記同居行で、
# 見出し＋注記全文を1件として受ける。「投信等普通取引」は
# 福証2026-12-17分の実表記で、同様に明示して受ける。
# 審査中・確認中の両指定が重なる銘柄は複合見出しの節に置かれる
# （東証2026-12-11分の実ファイル、3803が1銘柄）。どちらかへ
# 寄せず原文カテゴリで保持する。表示はsegmentのみで組み立てる
# ため影響なし
_HEADINGS = (
    ("内国株式優先株等売買単位の下段欄の符号iについては"
     "議決権種類株式を表す。", "category", "優先株等"),
    ("内国投信等出資証券の売買単位の下段欄()は額面を表す。単位(円)",
     "umbrella", None),
    ("内国株式優先株等", "category", "優先株等"),
    ("内国株式新株予約権証券", "category", "新株予約権証券"),
    ("内国投信等新投資口予約権証券", "category", "新投資口予約権証券"),
    ("内国投信等", "umbrella", None),
    ("外国投信等", "umbrella", None),
    ("投信等普通取引", "umbrella", None),
    ("投信等", "umbrella", None),
    ("内国投資信託受益証券", "category", "内国投資信託受益証券"),
    ("外国投資信託受益証券", "category", "外国投資信託受益証券"),
    ("外国投信受益証券", "category", "外国投資信託受益証券"),
    ("内国投資証券", "category", "内国投資証券"),
    ("外国投資証券", "category", "外国投資証券"),
    ("株価指数連動型投資信託", "category", "株価指数連動型投資信託"),
    ("不動産投資信託", "category", "不動産投資信託"),
    ("証券投資信託受益証券", "category", "証券投資信託受益証券"),
    ("新投資口予約権証券", "category", "新投資口予約権証券"),
    ("新株予約権証券", "category", "新株予約権証券"),
    ("優先株等", "category", "優先株等"),
    ("出資証券", "category", "出資証券"),
    ("内国株式", "category", "内国株式"),
    ("外国株式", "category", "外国株式"),
    ("単独上場銘柄", "category", "単独上場"),
    ("重複上場銘柄", "category", "重複上場"),
    ("TOKYOPROMarket銘柄", "segment", "PRO"),
    ("FukuokaPROMarket銘柄", "segment", "PRO"),
    ("SapporoPROFrontierMarket銘柄", "segment", "PRO"),
    ("プライム市場", "segment", "プライム"),
    ("スタンダード市場", "segment", "スタンダード"),
    ("グロース市場", "segment", "グロース"),
    ("Q-Board銘柄", "segment", "Q-Board"),
    ("アンビシャス銘柄", "segment", "アンビシャス"),
    ("[監理銘柄(審査中)]", "special", "監理銘柄（審査中）"),
    ("[監理銘柄(確認中)]", "special", "監理銘柄（確認中）"),
    ("[監理銘柄(審査中・確認中)]", "special", "監理銘柄（審査中・確認中）"),
    ("監理銘柄(審査中)", "special", "監理銘柄（審査中）"),
    ("監理銘柄(確認中)", "special", "監理銘柄（確認中）"),
    ("《特別注意銘柄》", "special", "特別注意銘柄"),
    ("特別注意銘柄", "special", "特別注意銘柄"),
    ("[整理銘柄]", "special", "整理銘柄"),
    ("整理銘柄", "special", "整理銘柄"),
)
# ヘッダー・フッター・注記の許容リスト（実ファイルで確認した形）
_IGNORED_PREFIXES = (
    "午前(", "売買売買高加重", "売買高売買代金", "コード単位銘柄名",
    "コード銘柄名", "単位始値", "始値高値", "最終約定", "円[",
    "千口/", "立会内取引", "立会市場普通取引", "株式相場表",
    "福岡証券取引所", "札幌証券取引所", "1.売買単位欄",
)
_IGNORED_EXACT = {"コード", "銘柄名", "単位", "売買", "普通取引", "Q-Board"}


def _heading_key(line):
    return unicodedata.normalize("NFKC", re.sub(r"\s+", "", line))


def _match_heading(key):
    for prefix, kind, value in _HEADINGS:
        if key.startswith(prefix) and not _JAPANESE_RE.search(
                key[len(prefix):]):
            return kind, value
    industry = normalize_industry(key)
    for name in INDUSTRIES:
        if industry.startswith(name) and not _JAPANESE_RE.search(
                industry[len(name):]):
            return "industry", name
    return None


def _is_ignored(line, key):
    return (
        not _JAPANESE_RE.search(line)
        or key in _IGNORED_EXACT
        or key.startswith(_IGNORED_PREFIXES)
        or _DATE_RE.match(key) is not None
        or re.fullmatch(r"[%円\[\]\\().,\d]+", key) is not None
    )


def _parse_session_market(market, text):
    """東証・福証・札証（午前・午後の四本値形式）。"""
    lines = text.splitlines()
    # 冒頭の集計表（福証・札証）を避け、相場表の見出しから読む
    for i, line in enumerate(lines):
        if "Stock Quotations" in line:
            lines = lines[i + 1:]
            break
    tail_len = 13 if market == "東証" else 14
    state = _HeadingState(market)
    rows = []
    seen = set()
    for line in lines:
        if market == "東証" and re.search(
                r"日\(.+\)\s+2-\s*\d+\s*$", line.strip()):
            break  # 第2部（当日決済）以降は対象外
        key = _heading_key(line)
        if market != "東証" and key.startswith("当日決済取引"):
            break  # 当日決済以降は対象外
        m = _CODE_RE.match(line)
        tm = _TABLE_CODE_RE.match(line)
        if tm and not m:
            code = tm.group(1)
            name = _strip_unit(_is_no_trade_table_row(line))
            row = QuotationRow(code, None, None, None, None, None, 0, False)
        elif m:
            code = m.group(1)
            tokens = line.split()
            if len(tokens) < tail_len + 2:
                raise ValueError(f"相場表の行が短すぎます: {line[:80]}")
            tail = tokens[-tail_len:]
            am = _session(tail[0:4])
            pm = _session(tail[4:8])
            # tail[8]=最終気配（使わない）、tail[9]=前日比
            volume_token = tail[11] if market == "東証" else tail[12]
            if volume_token in _DASHES:
                volume = 0
            elif _NUMBER_RE.match(volume_token):
                volume = _num(volume_token)
                if market == "東証":
                    volume = round(volume * 1000)  # 千株 -> 株
                else:
                    volume = int(volume)
            else:
                raise ValueError(f"売買高の形式が想定外です: {line[:80]}")
            name = _strip_unit(" ".join(tokens[1:-tail_len]))
            row = _row_from_sessions(code, am, pm, tail[9], volume)
        elif not line.strip() or _is_ignored(line, key):
            continue
        elif re.match(r"^\s*\d{5}\s", line) \
                and state.category == "優先株等":
            continue  # 優先株は5桁コードで対象外（実ファイルの形）
        else:
            heading = _match_heading(key)
            if heading is None:
                raise ValueError(
                    f"相場表の見出しが想定外です: {line.strip()[:80]}")
            state.apply(*heading)
            continue
        if code in seen:
            raise ValueError(f"銘柄コードが重複しています: {code}")
        seen.add(code)
        rows.append(replace(row, **state.meta(name)))
    return rows
