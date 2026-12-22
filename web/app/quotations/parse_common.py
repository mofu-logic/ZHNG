"""株式相場表解析の共通部（市場一覧・行・見出し状態）。

セッション形式（parse_session）と名証（parse_nagoya）の両方が使う
部品を置く。市場固有の行形式・見出しの拾い方は各モジュール側に
置く。ただし見出し状態（_HeadingState）の状態遷移には市場別分岐が
3か所残り（東証では監理・整理をカテゴリとして持ち、名証の監理節
では区分・業種を空にし、区分見出しで特別節を外す条件も東証と
他市場で異なる）、銘柄名の接頭辞除去（_clean_name）にも市場条件が
残る。市場ごとのクラス分割はしていない。
"""
import re
from dataclasses import dataclass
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
# 東証33業種を持たないカテゴリ。REIT系は業種「REIT」、ETF系は
# 業種「ETF」とし（ADR 036）、残りは業種なしとする
_REIT_CATEGORIES = {"内国投資証券", "外国投資証券", "不動産投資信託"}
_ETF_CATEGORIES = {
    "内国投資信託受益証券", "外国投資信託受益証券",
    "株価指数連動型投資信託", "証券投資信託受益証券",
}
_FUND_CATEGORIES = {"出資証券", "新投資口予約権証券", "新株予約権証券"}

_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_NUMBER_RE = re.compile(r"^[+-]?[\d,]+(?:\.\d+)?$")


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
        if self.special:
            # 監理・整理・特別注意の小節では、直前のカテゴリ由来の
            # 業種（REIT・ETF等）を引き継がない。業種見出しが
            # あればその業種、無ければ業種なしとする
            industry = self.industry
        elif self.base in _REIT_CATEGORIES:
            industry = "REIT"
        elif self.base in _ETF_CATEGORIES:
            industry = "ETF"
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
