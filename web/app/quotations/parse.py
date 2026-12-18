"""株式相場表（日報PDF）のテキスト解析（Issue #502）。

入力は pdftotext -layout で変換したテキスト。MarkItDown
（pdf-converter）も検証したが、福証・札証では表形式に崩れた行で
列や行自体が欠落したため、既存の抽出方法（レイアウト保持の
テキスト化）を採用した（東証・名証では両者の解析結果が一致する
ことを実ファイルで確認済み）。実ファイルで検証した形式だけを
受け付け、想定外の行は例外にして取り込み失敗として表面化させる
（黙って落とすと欠損に気づけないため）。

市場ごとの形式:
- 東証: 第1部「立会市場普通取引」だけを対象にする（後段の当日決済・
  発行日決済・立会外にも同じコードが現れるため、ページ番号 2- 以降で
  打ち切る）。午前・午後それぞれ四本値、最終気配、前日比、VWAP、
  売買高（千株）、売買代金。売買なし行は表形式で出ることがある。
- 福証・札証: 東証とほぼ同じだが最終約定年月日の列が1つ増え、
  売買高は株単位。「－」ではなく半角ハイフンで出る。
- 名証: 2段組み。コードは末尾0付き5文字で、通常の4文字へ正規化
  する。四本値＋前日比＋売買高（千株、§は1株単位）。売買なしは
  最終気配だけが載る（ｹ付き、または価格単独）。

共通の決まり:
- 終値は午後の終値、午後が無ければ午前の終値。両方無ければ
  売買なし（close=None）で、最終気配は終値にしない。
- 前日終値は「終値－前日比」で導出する。前日比が無い行は None。
"""
import re
from dataclasses import dataclass
from datetime import date

MARKETS = ("東証", "名証", "福証", "札証")

_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_CODE_RE = re.compile(r"^\s*([0-9]{3}[0-9A-Z])\s+(.*)$")
_TABLE_CODE_RE = re.compile(r"^\|\s*([0-9]{3}[0-9A-Z])\s*\|")
_NUMBER_RE = re.compile(r"^[+-]?[\d,]+(?:\.\d+)?$")
_DASHES = {"－", "-", "―"}


@dataclass(frozen=True)
class QuotationRow:
    code: str
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    prev_close: float | None
    volume: int
    traded: bool


def _num(token):
    return float(token.replace(",", ""))


def _extract_date(text):
    m = _DATE_RE.search(text)
    if not m:
        raise ValueError("相場表の日付が見つかりませんでした")
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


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
    売買なし行だけだった）。"""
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
    return True


def _parse_session_market(market, text):
    """東証・福証・札証（午前・午後の四本値形式）。"""
    lines = text.splitlines()
    # 冒頭の集計表（福証・札証）を避け、相場表の見出しから読む
    for i, line in enumerate(lines):
        if "Stock Quotations" in line:
            lines = lines[i + 1:]
            break
    tail_len = 13 if market == "東証" else 14
    rows = []
    seen = set()
    for line in lines:
        if market == "東証" and re.search(
                r"日\(.+\)\s+2-\s*\d+\s*$", line.strip()):
            break  # 第2部（当日決済）以降は対象外
        m = _CODE_RE.match(line)
        tm = _TABLE_CODE_RE.match(line)
        if tm and not m:
            code = tm.group(1)
            _is_no_trade_table_row(line)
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
            volume_token = tail[-2]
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
            row = _row_from_sessions(code, am, pm, tail[9], volume)
        else:
            continue
        if code in seen:
            raise ValueError(f"銘柄コードが重複しています: {code}")
        seen.add(code)
        rows.append(row)
    return rows


# コードの直後は1〜3文字の空白＋銘柄名（マーカー含む）。最終気配の
# 価格も5桁になりうるが、その後ろは大きな空白＋次のコードか行末で
# あるため、この形ではコードと誤認しない。
_NSE_CODE_RE = re.compile(
    r"(?<![0-9A-Z])([0-9]{3}[0-9A-Z]0)[ ]{1,3}(?=[^\s0-9])")


def _nse_tail(segment):
    tokens = segment.split()
    for i, token in enumerate(tokens):
        if token.startswith(("＜", "【")):
            tokens = tokens[:i]
            break
    for i, token in enumerate(tokens):
        if _NUMBER_RE.match(token) or token in ("ｹ", "§"):
            return tokens[i:]
    return []


def _nse_row(code5, segment):
    code = code5[:-1]  # 末尾0を落として4文字へ正規化
    tail = _nse_tail(segment)
    # 末尾の注記（監理銘柄など）は価格ではないため落とす
    while tail and not (
        _NUMBER_RE.match(tail[-1]) or tail[-1] in ("ｹ", "§")
    ):
        tail = tail[:-1]
    if len(tail) == 1 or (len(tail) == 2 and tail[0] == "ｹ"):
        # 最終気配だけ＝売買なし。気配値は終値にしない
        return QuotationRow(code, None, None, None, None, None, 0, False)
    if len(tail) not in (5, 6, 7, 8):
        raise ValueError(f"名証の相場表の行形式が想定外です: {code5} {tail}")
    open_, high, low, close = (_num(t) for t in tail[:4])
    rest = tail[4:]
    net = 0.0
    if rest and re.match(r"^[+-][\d,]+(?:\.\d+)?$", rest[0]):
        net = _num(rest[0])
        rest = rest[1:]
    if rest[:1] == ["ｹ"]:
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


def _parse_nagoya(text):
    rows = []
    seen = set()
    for line in text.splitlines():
        if "N-NET" in line or line.startswith("債券"):
            break  # 立会外・債券以降は対象外
        footer = re.search(r"株券(\d+)/(\d+)ページ", line)
        if footer and footer.group(1) == footer.group(2):
            break  # 株券の最終ページまで読んだ
        matches = list(_NSE_CODE_RE.finditer(line))
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(line)
            row = _nse_row(m.group(1), line[m.end():end])
            if row.code in seen:
                raise ValueError(f"銘柄コードが重複しています: {row.code}")
            seen.add(row.code)
            rows.append(row)
    return rows


def parse_quotations(market, text):
    """相場表テキストを (snap_date, [QuotationRow]) に解析する。"""
    if market not in MARKETS:
        raise ValueError(f"未知の市場です: {market}")
    snap_date = _extract_date(text)
    if market == "名証":
        rows = _parse_nagoya(text)
    else:
        rows = _parse_session_market(market, text)
    if not rows:
        raise ValueError(f"{market}の相場表から銘柄行を読めませんでした")
    return snap_date, rows
