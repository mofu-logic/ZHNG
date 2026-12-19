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
  売買高は株単位。「－」ではなく半角ハイフンで出る。当日決済取引
  以降は対象外として打ち切る。
- 名証: 2段組み。コードは末尾0付き5文字で、通常の4文字へ正規化
  する。四本値＋前日比＋売買高（千株、§は1株単位）。売買なしは
  最終気配だけが載る（ｹ付き、価格単独、または売買高欄に§だけが
  残る形）。見出しの状態が
  列をまたぐため、ページごとに左列→右列の順で処理する。

見出し（市場区分・カテゴリ・業種）と銘柄名の略称も読む。見出しの
字間空白は無視し、業種は空白除去と中黒の寄せで33業種の正式名に
そろえる。接頭辞（Ｇ－等）は区分・カテゴリ条件付きでのみ除去する。
見出し文脈の無い行は区分等を None とし、価格解析は壊さない。

共通の決まり:
- 終値は午後の終値、午後が無ければ午前の終値。両方無ければ
  売買なし（close=None）で、最終気配は終値にしない。
- 前日終値は「終値－前日比」で導出する。前日比が無い行は None。
"""
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date

MARKETS = ("東証", "名証", "福証", "札証")

# 東証33業種の正式名（config.TSE_INDUSTRIES と同じ内容に保つ。
# config は DATABASE_URL を要求するためここでは import しない）
INDUSTRIES = (
    "水産・農林業", "鉱業", "建設業", "食料品", "繊維製品",
    "パルプ・紙", "化学", "医薬品", "石油・石炭製品", "ゴム製品",
    "ガラス・土石製品", "鉄鋼", "非鉄金属", "金属製品", "機械",
    "電気機器", "輸送用機器", "精密機器", "その他製品", "電気・ガス業",
    "陸運業", "海運業", "空運業", "倉庫・運輸関連業", "情報・通信業",
    "卸売業", "小売業", "銀行業", "証券、商品先物取引業", "保険業",
    "その他金融業", "不動産業", "サービス業",
)
# 業種を持たないカテゴリ。REIT系だけ業種を「REIT」とする
_REIT_CATEGORIES = {"内国投資証券", "外国投資証券", "不動産投資信託"}
_FUND_CATEGORIES = {
    "内国投資信託受益証券", "外国投資信託受益証券", "出資証券",
    "新投資口予約権証券", "新株予約権証券", "株価指数連動型投資信託",
    "証券投資信託受益証券",
}

_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_CODE_RE = re.compile(r"^\s*([0-9]{3}[0-9A-Z])\s+(.*)$")
_TABLE_CODE_RE = re.compile(r"^\|\s*([0-9]{3}[0-9A-Z])\s*\|")
_NUMBER_RE = re.compile(r"^[+-]?[\d,]+(?:\.\d+)?$")
_DASHES = {"－", "-", "―"}
_JAPANESE_RE = re.compile(r"[ぁ-んァ-ヶ一-龥]")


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
    short_name: str | None = None
    segment: str | None = None
    category: str | None = None
    industry: str | None = None


def _num(token):
    return float(token.replace(",", ""))


def _extract_date(text):
    m = _DATE_RE.search(text)
    if not m:
        raise ValueError("相場表の日付が見つかりませんでした")
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def normalize_industry(name):
    """業種表記を33業種の正式名へ寄せる（空白除去・中黒の寄せ）。"""
    name = re.sub(r"\s+", "", name).replace("･", "・")
    return {"証券・商品先物取引業": "証券、商品先物取引業"}.get(name, name)


class _HeadingState:
    """見出しの状態（カテゴリ・市場区分・業種）を追う。

    監理・整理は東証では区分見出しを伴う節のためカテゴリとして
    持ち、福証・札証では区分ブロック内の小節として重ねる。
    特別注意は区分ブロック末尾の小節で、次の区分見出しで外れる。
    名証の監理節は区分・業種見出しを持たないため空にする。
    """

    def __init__(self, market):
        self.market = market
        self.base = None
        self.segment = None
        self.industry = None
        self.special = None
        self.special_rows = False

    @property
    def category(self):
        return self.special or self.base

    def apply(self, kind, value):
        if kind == "category":
            self.base = value
            self.special = None
            self.segment = "本則" if value in ("単独上場", "重複上場") \
                else None
            self.industry = None
        elif kind == "umbrella":
            self.base = self.special = self.segment = None
            self.industry = None
        elif kind == "segment":
            if self.special and self.special_rows and (
                    self.market != "東証"
                    or self.special.startswith("特別注意")):
                self.special = None
            self.segment = value
            self.industry = None
        elif kind == "industry":
            self.industry = value
        elif self.market == "東証" and not value.startswith("特別注意"):
            self.base = value
            self.special = self.segment = self.industry = None
        else:
            self.special = value
            self.special_rows = False
            if self.market == "名証":
                self.segment = self.industry = None

    def meta(self, name):
        if self.base in _REIT_CATEGORIES:
            industry = "REIT"
        elif self.base in _FUND_CATEGORIES:
            industry = None
        else:
            industry = self.industry
        if self.special:
            self.special_rows = True
        return {
            "short_name": _clean_name(
                name, self.market, self.segment, self.category),
            "segment": self.segment,
            "category": self.category,
            "industry": industry,
        }


def _clean_name(name, market, segment, category):
    """区分・カテゴリ条件付きで接頭辞を除去する。

    条件外の接頭辞（正式名の一部）は消さない。
    """
    prefixes = []
    if segment == "グロース":
        prefixes += ["Ｇ－", "G-"]
    if segment == "Q-Board":
        prefixes += ["Ｑ-", "Q-"]
    if segment == "PRO" and market == "東証":
        prefixes += ["Ｐ－", "P-"]
    if segment == "PRO" and market == "福証":
        prefixes += ["Ｆ-", "F-"]
    if category in _REIT_CATEGORIES:
        prefixes += ["Ｒ－", "R-", "Ｉ－", "I-"]
    for prefix in prefixes:
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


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
        if _NUMBER_RE.match(token) or token in ("ｹ", "§"):
            return tokens[i:]
    return []


def _nse_name(segment):
    name = []
    for token in segment.split():
        if token.startswith(("＜", "【")) or _NUMBER_RE.match(token) \
                or token in ("ｹ", "§"):
            break
        name.append(token)
    # 売買単位記号（Ａ＝1株等）と貸借・信用の記号（●○）を除く
    return re.sub(r"^[A-C]?[●○◎△□◇＃]", "", " ".join(name))


def _nse_row(code5, segment):
    code = code5[:-1]  # 末尾0を落として4文字へ正規化
    tail = _nse_tail(segment)
    # 末尾の注記（監理銘柄など）は価格ではないため落とす
    while tail and not (
        _NUMBER_RE.match(tail[-1]) or tail[-1] in ("ｹ", "§")
    ):
        tail = tail[:-1]
    if len(tail) == 1 or (len(tail) == 2 and tail[0] == "ｹ") \
            or (len(tail) == 2 and tail[1] == "§"
                and _NUMBER_RE.match(tail[0])):
        # 最終気配だけ＝売買なし（売買高欄に§だけが残り数量が空欄の
        # 形を含む。§は1株単位の記号で保持しない）。気配値は終値にしない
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
