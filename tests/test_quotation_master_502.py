"""Issue #502 PR1: 相場表由来マスタ（解析拡張＋保持＋登録済み反映）。

仕様記録: Issue #502 コメント 7832870846（実ファイル検証）と
7832877849（進め方決定）の PR1 範囲。新規登録の解決（PR2）は
含めない。実ファイル全文は使わず、検証結果に基づく最小の合成
テキスト（見出し・名証2段組み・接頭辞・カテゴリ・表記揺れ）で
契約を固定する。

このテストが固定する契約（実装担当向け）:
- QuotationRow に short_name / segment / category / industry を
  追加する（既定 None。価格解析の既存振る舞いは変えない）。
  segment は表示用の市場区分（プライム／メイン／本則／Q-Board／
  アンビシャス／PRO 等、区分なしは None）、category は
  内国株式／外国株式／単独上場／重複上場／投資証券等のカテゴリ
  （名証の通常株式は None）、industry は33業種正式名
  （REIT は "REIT"、ETF系4種類は "ETF"、他は業種なし None。#651）。
- 本体DBに quotation_master(code, market, segment, category,
  industry, short_name, snap_date) を持ち、主キーは
  (code, market)。マイグレーションで作る。市場ごとの最新
  取り込み分だけが有効で、同日再取り込みはその日の分を置き換え、
  古い日付の取り込みでマスタを巻き戻さない。
- 登録済み銘柄への反映は夜間バッチの J-Quants 反映
  （apply_jquants_updates）の中で行う。J-Quants マスタにある
  銘柄は上書きせず、無い銘柄だけ相場表由来で market / industry
  を埋める。市場間の優先は東証＞名証＞福証＞札証。銘柄名は
  略称で上書きしない。業種が無いカテゴリでは既存業種を消さない。
  （Issue #587 で、相場表取り込み時にも登録済み銘柄の市場・
  業種を反映し、夜間反映でマスタに無い銘柄の名前を EDINET
  正式名で更新する形に広がった。仕様は
  tests/test_freshness_587.py。）
- tests/conftest.py の TABLES に quotation_master を足し、
  テスト間でマスタ行が漏れないようにする（このファイルの
  DBテストは自前でも空にするが、他テストの取り込み分が
  夜間バッチ反映へ漏れるのを防ぐため）。
"""
import unicodedata
from datetime import date
from itertools import zip_longest
from pathlib import Path

import pytest

from app.quotations import parse as qparse
from app.quotations import service as qsvc

DAY = 17
SNAP = date(2026, 12, DAY)


# ------------------------------------------------------------ 合成テキスト

def _session_row(code, name, close=1000, market="東証"):
    """東証／福証／札証の通常行。name は売買単位100に続けて書く。"""
    prices = " ".join([str(close)] * 8)
    if market == "東証":
        return (f"{code} 100{name} {prices} － +0"
                " 1000.0000 1.0 100")
    return (f"{code} 100{name} {prices} - 0 -"
            " 1000.0000 100 100.0")


def _tse_text(lines, day=DAY):
    return "\n".join([
        f"2026年12月{day}日(木曜日) 1-1",
        "Stock Quotations",
        "立 会 市 場 普 通 取 引",
        *lines,
        f"2026年12月{day}日(木曜日) 2-1",
        _session_row("9999", "対象外", 9999),
    ]) + "\n"


def _regional_text(market, lines, day=DAY):
    exchange = {"福証": "福岡", "札証": "札幌"}[market]
    return "\n".join([
        f"{exchange}証券取引所",
        f"2026年12月{day}日(木曜日)",
        "Stock Quotations",
        *lines,
    ]) + "\n"


def _fse_row(code, name, close=1000):
    return _session_row(code, name, close, market="福証")


def _sse_row(code, name, close=1000):
    return _session_row(code, name, close, market="札証")


TSE_LINES = [
    "内 国 株 式",
    "プライム市場",
    "卸売業",
    _session_row("1301", "極洋", 4570),
    "KYOKUYOCO.,LTD.",
    "化 学",
    "4972 # 100綜研化学 1000 1000 1000 1000"
    " 1000 1000 1000 1000 － +0 1000.0000 1.0 100",
    "証券、商品先物取引業",
    _session_row("8601", "テスト証券"),
    "情報･通信業",
    _session_row("9432", "テスト通信"),
    "スタンダード市場",
    "小売業",
    _session_row("1234", "Ｇ－保持テスト"),
    "グロース市場",
    "サービス業",
    _session_row("9225", "Ｇ－ブリッジ"),
    _session_row("6070", "Ｊ－ＭＡＸ"),
    "TOKYO PRO Market銘柄",
    "情報・通信業",
    "| 1445 | 100Ｐ－ひかりＨＤ |     | －   | －   | －   |"
    " －   | －   | －   | －   | －   | －   | －   | －   |",
    _session_row("2345", "Ｐ－プロテスト"),
    "外国株式",
    "プライム市場",
    "卸売業",
    _session_row("3456", "外国テスト"),
    "監理銘柄（確認中）",
    "スタンダード市場",
    "小売業",
    _session_row("4567", "監理テスト"),
    "整理銘柄",
    "グロース市場",
    "サービス業",
    _session_row("5678", "Ｇ－整理テスト"),
    "特別注意銘柄",
    "プライム市場",
    "銀行業",
    _session_row("6789", "注意テスト"),
    "優先株等",
    "新株予約権証券",
    "内国投資信託受益証券",
    _session_row("1306", "ＮＦＴＯＰＩＸ"),
    "内国投資証券",
    _session_row("8951", "Ｒ－テストＲＥＩＴ"),
    "外国投資信託受益証券",
    _session_row("7890", "外国投信"),
    "外国投資証券",
    _session_row("8901", "Ｒ－外国ＲＥＩＴ"),
    "出資証券",
    _session_row("9012", "出資テスト"),
    "新投資口予約権証券",
    _session_row("9023", "新投資口テスト"),
]

FSE_LINES = [
    "単 独 上 場 銘 柄",
    "サ ー ビ ス 業",
    _fse_row("6076", "アメイズ"),
    "| 1999 | 100サイタHD |     | -   |     | - - |     |"
    " - - | -   | -   | -   | ｳ3,570 | -   | (26.12.15) |"
    "     | -   | -   |     | -   |",
    "建 設 業",
    _fse_row("1771", "日本乾溜"),
    "Q-Board銘柄",
    "小 売 業",
    _fse_row("1234", "Ｑ-キューテスト"),
    "Fukuoka PRO Market銘柄",
    "情 報 ・ 通 信 業",
    _fse_row("2345", "Ｆ-エフテスト"),
    "重 複 上 場 銘 柄",
    "卸 売 業",
    _fse_row("3456", "Ｑ-保持テスト"),
    "特 別 注 意 銘 柄",
    "銀 行 業",
    _fse_row("4567", "注意テスト"),
    "整 理 銘 柄",
    "小 売 業",
    _fse_row("5678", "整理テスト"),
    "投 信 等",
    "株 価 指 数 連 動 型 投 資 信 託",
    _fse_row("1357", "指数投信"),
    "不 動 産 投 資 信 託",
    _fse_row("8951", "福証ＲＥＩＴ"),
]

SSE_LINES = [
    "単独上場銘柄",
    "卸売業",
    _sse_row("1111", "本則テスト"),
    "アンビシャス銘柄",
    "小 売 業",
    _sse_row("2928", "ＲＩＺＡＰ Ｇ"),
    "Sapporo PRO Frontier Market銘柄",
    "サービス業",
    _sse_row("2222", "札証プロ"),
    "重複上場銘柄",
    "化 学",
    _sse_row("3333", "重複テスト"),
    "投信等",
    "株価指数連動型投資信託",
    _sse_row("4444", "札証投信"),
]

NSE_HEADER = (
    "コード 銘 柄 名 始 値 高 値 安 値 終 値 前日比 最終気配 売買高"
    " コード 銘 柄 名 始 値 高 値 安 値 終 値 前日比 最終気配 売買高"
)
# 右列の開始位置（表示幅）。NSE_HEADER の2つ目の「コード」と同じ
NSE_RIGHT_COL = 63


def _disp_width(text):
    return sum(
        2 if unicodedata.east_asian_width(c) in "WF" else 1
        for c in text)


def _nse_page(left, right):
    lines = [NSE_HEADER]
    for left_item, right_item in zip_longest(left, right, fillvalue=""):
        pad = " " * max(1, NSE_RIGHT_COL - _disp_width(left_item))
        lines.append((left_item + pad + right_item).rstrip())
    return lines


def _nse_text(pages, day=DAY):
    lines = [
        f"立会取引 株券 名古屋証券取引所日報 2026年12月{day}日 （木曜日）",
    ]
    for i, (left, right) in enumerate(pages, start=1):
        lines += _nse_page(left, right)
        lines.append(f"株券{i}/{len(pages)}ページ")
    lines.append("N-NET取引（単一銘柄取引、終値取引）1/1ページ")
    lines.append("99990 ○対象外 1 1 1 1 +0 1.0")
    return "\n".join(lines) + "\n"


def _nse_row(code, name, close=1000):
    return (f"{code}0 ●{name} {close} {close} {close} {close}"
            " +0 1.0")


# 8228の業種見出し＜卸売業＞は左列の下方、8228自体は右列の上方。
# ページごとに左列→右列の順で読まないと業種を取り違える実例の形。
NSE_PAGES = [
    (
        ["【メイン市場】", "＜小売業＞", _nse_row("1111", "左小売"),
         "＜卸売業＞"],
        [_nse_row("8228", "マルイチ産商"), "＜化 学＞",
         _nse_row("3333", "右化学")],
    ),
    (
        [_nse_row("4444", "次頁化学"), "【ネクスト市場】",
         "＜サービス業＞", _nse_row("5555", "左サービス")],
        [_nse_row("6666", "右サービス"), "【証券投資信託受益証券】",
         "15530 B●ＭＸＳ東海 5267 5276 5261 5261 +42 § 250",
         "監理銘柄（確認中）", _nse_row("7630", "壱番屋")],
    ),
]

TSE_TEXT = _tse_text(TSE_LINES)
FSE_TEXT = _regional_text("福証", FSE_LINES)
SSE_TEXT = _regional_text("札証", SSE_LINES)
NSE_TEXT = _nse_text(NSE_PAGES)


def _by_code(rows):
    return {r.code: r for r in rows}


def _meta(row):
    return (row.short_name, row.segment, row.category, row.industry)


# ------------------------------------------------------------------ parser

def test_parse_tse_headings_names_and_categories():
    snap_date, rows = qparse.parse_quotations("東証", TSE_TEXT)
    assert snap_date == SNAP
    by = _by_code(rows)
    assert "9999" not in by  # 第2部以降は対象外のまま
    assert _meta(by["1301"]) == ("極洋", "プライム", "内国株式", "卸売業")
    assert by["1301"].close == 4570  # 価格解析は従来どおり
    # 字間空白の見出しと「# 100」マーカー付き行
    assert _meta(by["4972"]) == ("綜研化学", "プライム", "内国株式", "化学")
    assert by["8601"].industry == "証券、商品先物取引業"
    # J-Quants式の中黒「･」も33業種正式名へ寄せる
    assert by["9432"].industry == "情報・通信業"
    # 接頭辞は区分・カテゴリ条件付きでのみ除去する
    assert _meta(by["1234"]) == (
        "Ｇ－保持テスト", "スタンダード", "内国株式", "小売業")
    assert _meta(by["9225"]) == (
        "ブリッジ", "グロース", "内国株式", "サービス業")
    assert by["6070"].short_name == "Ｊ－ＭＡＸ"
    # PROは区分「PRO」。表形式（売買なし）行でも略称を読む
    assert _meta(by["1445"]) == (
        "ひかりＨＤ", "PRO", "内国株式", "情報・通信業")
    assert by["1445"].traded is False
    assert _meta(by["2345"]) == (
        "プロテスト", "PRO", "内国株式", "情報・通信業")
    assert _meta(by["3456"]) == ("外国テスト", "プライム", "外国株式", "卸売業")
    # 監理・整理・特別注意は小見出しの区分・業種が付く
    assert by["4567"].segment == "スタンダード"
    assert by["4567"].industry == "小売業"
    assert "監理" in by["4567"].category
    assert _meta(by["5678"])[:2] == ("整理テスト", "グロース")
    assert "整理" in by["5678"].category
    assert by["6789"].segment == "プライム"
    assert by["6789"].industry == "銀行業"
    assert "特別注意" in by["6789"].category
    # ETF・REIT・出資証券等はカテゴリと略称を保持し、業種は
    # REITが「REIT」、ETF系が「ETF」（#651）、他は空欄（None）。区分も無い
    assert _meta(by["1306"]) == (
        "ＮＦＴＯＰＩＸ", None, "内国投資信託受益証券", "ETF")
    assert _meta(by["8951"]) == (
        "テストＲＥＩＴ", None, "内国投資証券", "REIT")
    assert _meta(by["7890"]) == (
        "外国投信", None, "外国投資信託受益証券", "ETF")
    assert _meta(by["8901"]) == (
        "外国ＲＥＩＴ", None, "外国投資証券", "REIT")
    assert _meta(by["9012"]) == ("出資テスト", None, "出資証券", None)
    assert _meta(by["9023"]) == (
        "新投資口テスト", None, "新投資口予約権証券", None)


def test_parse_tse_combined_supervision_heading_526():
    # Issue #526: 東証2026-12-11分の複合見出し
    # 「[ 監 理 銘 柄 （審査中・確認中） ]」を受け付ける。
    # 配下はグロース市場・情報・通信業で、保持メタは
    # segment=グロース（市場表示は「東証（グロース）」のまま）、
    # category=監理銘柄（審査中・確認中）、industry=情報・通信業、
    # 略称はグロース接頭辞「Ｇ－」を除去した形になる
    text = _tse_text([
        "[ 監 理 銘 柄 （審査中・確認中） ]",
        "グロース市場",
        "情報・通信業",
        _session_row("3803", "Ｇ－監理複合テスト"),
    ])
    _, rows = qparse.parse_quotations("東証", text)
    by = _by_code(rows)
    assert _meta(by["3803"]) == (
        "監理複合テスト", "グロース",
        "監理銘柄（審査中・確認中）", "情報・通信業")


def test_parse_fse_headings_spaced_and_prefixes():
    snap_date, rows = qparse.parse_quotations("福証", FSE_TEXT)
    assert snap_date == SNAP
    by = _by_code(rows)
    # 単独／重複の節でQ-Board／PRO見出しが付かない部分が本則
    assert _meta(by["6076"]) == ("アメイズ", "本則", "単独上場", "サービス業")
    assert _meta(by["1999"]) == ("サイタHD", "本則", "単独上場", "サービス業")
    assert by["1999"].traded is False
    assert _meta(by["1771"]) == ("日本乾溜", "本則", "単独上場", "建設業")
    assert _meta(by["1234"]) == (
        "キューテスト", "Q-Board", "単独上場", "小売業")
    assert _meta(by["2345"]) == (
        "エフテスト", "PRO", "単独上場", "情報・通信業")
    # 本則では「Ｑ-」を接頭辞として消さない
    assert _meta(by["3456"]) == (
        "Ｑ-保持テスト", "本則", "重複上場", "卸売業")
    assert by["4567"].industry == "銀行業"
    assert "特別注意" in by["4567"].category
    assert by["5678"].industry == "小売業"
    assert "整理" in by["5678"].category
    assert _meta(by["1357"]) == (
        "指数投信", None, "株価指数連動型投資信託", "ETF")
    assert _meta(by["8951"]) == (
        "福証ＲＥＩＴ", None, "不動産投資信託", "REIT")


def test_parse_sse_headings_and_known_stock():
    snap_date, rows = qparse.parse_quotations("札証", SSE_TEXT)
    assert snap_date == SNAP
    by = _by_code(rows)
    assert _meta(by["1111"]) == ("本則テスト", "本則", "単独上場", "卸売業")
    # 既知銘柄2928: 札証（アンビシャス）・小売業。略称の空白は保つ
    assert _meta(by["2928"]) == (
        "ＲＩＺＡＰ Ｇ", "アンビシャス", "単独上場", "小売業")
    assert _meta(by["2222"]) == ("札証プロ", "PRO", "単独上場", "サービス業")
    assert _meta(by["3333"]) == ("重複テスト", "本則", "重複上場", "化学")
    assert _meta(by["4444"]) == (
        "札証投信", None, "株価指数連動型投資信託", "ETF")


def test_parse_nagoya_left_column_then_right_column_per_page():
    snap_date, rows = qparse.parse_quotations("名証", NSE_TEXT)
    assert snap_date == SNAP
    by = _by_code(rows)
    assert "9999" not in by
    assert _meta(by["1111"]) == ("左小売", "メイン", None, "小売業")
    # 既知銘柄8228: 左列下方の＜卸売業＞が右列上方の行に付く
    assert _meta(by["8228"]) == ("マルイチ産商", "メイン", None, "卸売業")
    assert _meta(by["3333"]) == ("右化学", "メイン", None, "化学")
    # 見出しの状態はページをまたいで引き継ぐ
    assert _meta(by["4444"]) == ("次頁化学", "メイン", None, "化学")
    assert _meta(by["5555"]) == ("左サービス", "ネクスト", None, "サービス業")
    # 右列上方の行は左列を読み終えた状態（ネクスト・サービス業）
    assert _meta(by["6666"]) == ("右サービス", "ネクスト", None, "サービス業")
    # 証券投資信託受益証券は区分なし・業種「ETF」（#651）。売買単位記号と●を除く
    assert _meta(by["1553"]) == (
        "ＭＸＳ東海", None, "証券投資信託受益証券", "ETF")
    assert by["1553"].volume == 250
    # 監理銘柄の節は区分・業種見出しが無く、拾えないまま保持する
    assert by["7630"].short_name == "壱番屋"
    assert by["7630"].segment is None
    assert by["7630"].industry is None
    assert "監理" in by["7630"].category


def test_parse_rows_without_heading_context_keep_price_parsing():
    # 見出しの無い従来形式の合成テキストでも価格解析は壊さない。
    # 区分・カテゴリ・業種は None、略称だけ読む
    text = _tse_text([_session_row("1301", "極洋", 4570)])
    _, rows = qparse.parse_quotations("東証", text)
    assert _meta(rows[0]) == ("極洋", None, None, None)
    assert rows[0].close == 4570
    text = _regional_text("福証", [_fse_row("1771", "日本乾溜", 850)])
    _, rows = qparse.parse_quotations("福証", text)
    assert _meta(rows[0]) == ("日本乾溜", None, None, None)
    assert rows[0].close == 850
    # 名証プレミア区分も読む
    text = _nse_text([(["【プレミア市場】", "＜卸売業＞",
                        _nse_row("8228", "マルイチ産商")], [])])
    _, rows = qparse.parse_quotations("名証", text)
    assert _meta(rows[0]) == ("マルイチ産商", "プレミア", None, "卸売業")


@pytest.mark.parametrize("market,text", [
    # 想定外の市場区分見出し
    ("東証", _tse_text(["内国株式", "未知市場", "卸売業",
                        _session_row("1301", "極洋")])),
    # 想定外の業種見出し
    ("東証", _tse_text(["内国株式", "プライム市場", "未知産業",
                        _session_row("1301", "極洋")])),
    # 既知見出し＋未知サブカテゴリ（前方一致で寄せない）
    ("東証", _tse_text(["内国株式未知カテゴリ", "プライム市場", "卸売業",
                        _session_row("1301", "極洋")])),
    ("東証", _tse_text(["投信等未知カテゴリ",
                        _session_row("1301", "極洋")])),
    # 想定外のカテゴリ見出し（字間空白あり）
    ("福証", _regional_text("福証", ["未 知 銘 柄", "卸 売 業",
                                     _fse_row("6076", "アメイズ")])),
    # 名証の想定外の区分・業種見出し
    ("名証", _nse_text([(["【未知市場】", "＜卸売業＞",
                          _nse_row("8228", "マルイチ産商")], [])])),
    ("名証", _nse_text([(["【メイン市場】", "＜未知業＞",
                          _nse_row("8228", "マルイチ産商")], [])])),
])
def test_parse_unknown_heading_is_failure_not_silent_drop(market, text):
    with pytest.raises(ValueError):
        qparse.parse_quotations(market, text)


def test_parse_tse_heading_with_cohabiting_note_passes():
    # 実ファイル（東証2026-12-17分）の注記同居行2形は従来どおり通る。
    # 未知サブカテゴリの例外化で巻き添えにしない
    text = _tse_text([
        "内国株式優先株等売買単位の下段欄の符号iについては"
        "議決権種類株式を表す。",
        "プライム市場",
        "建設業",
        _session_row("1234", "優先テスト"),
        "内国投信等出資証券の売買単位の下段欄()は額面を表す。単位(円)",
        _session_row("2345", "傘下テスト"),
        "出資証券",
        _session_row("3456", "出資テスト"),
    ])
    _, rows = qparse.parse_quotations("東証", text)
    by = _by_code(rows)
    assert _meta(by["1234"]) == ("優先テスト", "プライム", "優先株等", "建設業")
    # 内国投信等は傘見出しとして状態を消す
    assert _meta(by["2345"]) == ("傘下テスト", None, None, None)
    assert _meta(by["3456"]) == ("出資テスト", None, "出資証券", None)


def test_parse_fse_umbrella_heading_with_ordinary_trading():
    # 実ファイル（福証2026-12-17分）の「投信等普通取引」は
    # 傘見出しとして従来どおり通る
    text = _regional_text("福証", [
        "投 信 等 普 通 取 引",
        "株価指数連動型投資信託",
        _fse_row("1357", "指数投信"),
    ])
    _, rows = qparse.parse_quotations("福証", text)
    assert _meta(rows[0]) == ("指数投信", None, "株価指数連動型投資信託", "ETF")


def test_jquants_industry_label_normalizes_securities_sector():
    from app.jquants_master import industry_label
    assert industry_label(
        {"sector33_name": "証券･商品先物取引業"}) == "証券、商品先物取引業"
    assert industry_label(
        {"sector33_name": "情報･通信業"}) == "情報・通信業"


def test_industry_aliases_match_config():
    # analysis-index は app.config を import できないため
    # jquants_master 側に写しを持つ。写しが正（config）と
    # 食い違わないことをここで担保する（定期メンテナンス）。
    from app.config import INDUSTRY_ALIASES as config_aliases
    from app.jquants_master import INDUSTRY_ALIASES as master_aliases
    from app.jquants_master import industry_label
    assert master_aliases == config_aliases
    assert industry_label({"sector33_name": "REIT銘柄一覧"}) == "REIT"


# ------------------------------------------------------------------ DB共通

def _clean_master(db):
    db.execute(
        "DO $$ BEGIN IF to_regclass('public.quotation_master')"
        " IS NOT NULL THEN TRUNCATE quotation_master; END IF; END $$")
    db.commit()


def _import(db, market, text, day=DAY, pdf=b"%PDF-fake-1"):
    return qsvc.import_pdf_bytes(
        db, market, pdf, source="fake.pdf",
        expected_date=date(2026, 12, day),
        convert=lambda content: text)


def _master_rows(db, market=None):
    sql = ("SELECT code, market, segment, category, industry,"
           " short_name, snap_date FROM quotation_master")
    if market:
        rows = db.execute(
            sql + " WHERE market = %s ORDER BY code", (market,)).fetchall()
    else:
        rows = db.execute(sql + " ORDER BY market, code").fetchall()
    return [tuple(r.values()) for r in rows]


def _seed_stock(db, code, name, market, industry=None):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, %s, %s)", (code, name, market, industry))
    db.commit()


def _seed_jquants(db, entries):
    """entries: (code, name, market_name, sector33_name) の一覧。"""
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    ensure_master_schema(db)
    payload = {"data": [
        {"Date": "2026-09-25", "Code": f"{code}0", "CoName": name,
         "MktNm": market_name, "S33Nm": sector}
        for code, name, market_name, sector in entries]}
    store_master_rows(db, parse_master_payload(payload))
    db.commit()


def _apply(db):
    from app.jquants_apply import apply_jquants_updates
    return apply_jquants_updates(db, db)


def _stock(db, code):
    return db.execute(
        "SELECT name, market, industry FROM stocks WHERE code = %s",
        (code,)).fetchone()


def _nse_minimal(code, name, segment="メイン", industry="卸売業", day=DAY):
    return _nse_text(
        [([f"【{segment}市場】", f"＜{industry}＞",
           _nse_row(code, name)], [])], day=day)


# ------------------------------------------------------------------ マスタ保持

def test_quotation_master_table_exists_and_stores_import(db):
    _clean_master(db)
    assert _master_rows(db) == []
    result = _import(db, "名証", NSE_TEXT)
    assert result["status"] == "success"
    rows = {r[0]: r for r in _master_rows(db, "名証")}
    assert rows["8228"] == (
        "8228", "名証", "メイン", None, "卸売業", "マルイチ産商", SNAP)
    assert rows["1553"][2:] == (
        None, "証券投資信託受益証券", "ETF", "ＭＸＳ東海", SNAP)
    assert rows["7630"][2] is None and rows["7630"][4] is None


def test_quotation_master_key_is_code_and_market(db):
    _clean_master(db)
    _import(db, "名証", _nse_minimal("2345", "優先テスト", "ネクスト",
                                     "サービス業"))
    _import(db, "福証", _regional_text("福証", [
        "単独上場銘柄", "Q-Board銘柄", "小売業",
        _fse_row("2345", "優先テスト")]))
    _import(db, "札証", _regional_text("札証", [
        "単独上場銘柄", "アンビシャス銘柄", "化学",
        _sse_row("2345", "優先テスト")]))
    rows = [r for r in _master_rows(db) if r[0] == "2345"]
    assert {(r[1], r[2]) for r in rows} == {
        ("名証", "ネクスト"), ("札証", "アンビシャス"),
        ("福証", "Q-Board")}


def test_quotation_master_reimport_idempotent_and_same_day_replaces(db):
    _clean_master(db)
    _import(db, "名証", NSE_TEXT, pdf=b"%PDF-fake-a")
    first = _master_rows(db, "名証")
    # 同じ内容を別ファイルとして再取り込みしても増えない・変わらない
    result = _import(db, "名証", NSE_TEXT, pdf=b"%PDF-fake-b")
    assert result["status"] == "success"
    assert _master_rows(db, "名証") == first
    # 同日の訂正版はその市場の分を丸ごと置き換える
    # （訂正版に無い銘柄が同日の有効分として残らない）
    _import(db, "名証",
            _nse_minimal("8228", "マルイチ産商", "ネクスト", "小売業"),
            pdf=b"%PDF-fake-c")
    assert _master_rows(db, "名証") == [(
        "8228", "名証", "ネクスト", None, "小売業", "マルイチ産商", SNAP)]


def test_quotation_master_older_import_does_not_roll_back(db):
    _clean_master(db)
    _seed_stock(db, "8228", "(株)マルイチ産商", "名証")
    _seed_jquants(db, [("9999", "無関係銘柄", "プライム", "化学")])
    _import(db, "名証", NSE_TEXT, day=17)
    # 古い日付の相場表を後から取り込んでも価格は入るが、
    # マスタは新しい取り込み分のまま巻き戻らない
    result = _import(
        db, "名証",
        _nse_minimal("8228", "マルイチ産商", "ネクスト", "小売業", day=16),
        day=16, pdf=b"%PDF-fake-old")
    assert result["status"] == "success"
    rows = {r[0]: r for r in _master_rows(db, "名証")}
    assert rows["8228"][2] == "メイン"
    assert rows["8228"][6] == date(2026, 12, 17)
    snap = db.execute(
        "SELECT close_price FROM daily_snapshots"
        " WHERE code = '8228' AND snap_date = '2026-12-16'").fetchone()
    assert snap is not None
    _apply(db)
    assert _stock(db, "8228")["market"] == "名証（メイン）"
    assert _stock(db, "8228")["industry"] == "卸売業"


def test_quotation_master_latest_import_only_is_valid(db):
    _clean_master(db)
    _seed_jquants(db, [("9999", "無関係銘柄", "プライム", "化学")])
    _import(db, "名証", NSE_TEXT, day=17)
    # 翌日の取り込みに8228が無ければ、古い行で反映しない。
    # 取り込み時の反映（#587）と切り分けるため、8228の登録は
    # 取り込みの後にする
    _import(db, "名証", _nse_minimal("1111", "左小売", day=18),
            day=18, pdf=b"%PDF-fake-next")
    assert [r[0] for r in _master_rows(db, "名証")] == ["1111"]
    _seed_stock(db, "8228", "(株)マルイチ産商", "名証")
    _apply(db)
    stock = _stock(db, "8228")
    assert stock["market"] == "名証"
    assert stock["industry"] is None


def test_failed_import_leaves_master_and_snapshots_unchanged(db):
    _clean_master(db)
    _import(db, "名証", NSE_TEXT, day=17)
    before = _master_rows(db, "名証")
    bad = _nse_text([(["【未知市場】", "＜卸売業＞",
                       _nse_row("8228", "マルイチ産商")], [])], day=18)
    result = _import(db, "名証", bad, day=18, pdf=b"%PDF-fake-bad")
    assert result["status"] == "failed"
    assert result["error"]
    assert _master_rows(db, "名証") == before
    snap = db.execute(
        "SELECT COUNT(*) AS n FROM daily_snapshots"
        " WHERE snap_date = '2026-12-18'").fetchone()
    assert snap["n"] == 0
    record = db.execute(
        "SELECT status FROM quotation_imports"
        " WHERE market = '名証' ORDER BY id DESC LIMIT 1").fetchone()
    assert record["status"] == "failed"


# ------------------------------------------------------------------ 反映

def test_apply_fills_known_three_stocks_from_quotation_master(db):
    _clean_master(db)
    _seed_stock(db, "8228", "(株)マルイチ産商", "名証", "卸売業")
    _seed_stock(db, "2928", "(株)ＲＩＺＡＰグループ", "札証")
    _seed_stock(db, "6076", "(株)アメイズ", "福証", "サービス業")
    _seed_jquants(db, [("9999", "無関係銘柄", "プライム", "化学")])
    _import(db, "名証", NSE_TEXT)
    _import(db, "札証", SSE_TEXT)
    _import(db, "福証", FSE_TEXT)
    _apply(db)
    # 市場区分まで埋まる。名前は略称で上書きしない
    assert tuple(_stock(db, "8228").values()) == (
        "(株)マルイチ産商", "名証（メイン）", "卸売業")
    assert tuple(_stock(db, "2928").values()) == (
        "(株)ＲＩＺＡＰグループ", "札証（アンビシャス）", "小売業")
    assert tuple(_stock(db, "6076").values()) == (
        "(株)アメイズ", "福証（本則）", "サービス業")


def test_apply_jquants_wins_over_quotation_master(db):
    _clean_master(db)
    _seed_stock(db, "1234", "旧名称", "名証", "小売業")
    _seed_jquants(db, [("1234", "正式名称", "プライム",
                        "証券･商品先物取引業")])
    _import(db, "名証", _nse_minimal("1234", "略称テスト"))
    _import(db, "東証", _tse_text([
        "内国株式", "グロース市場", "サービス業",
        _session_row("1234", "Ｇ－略称テスト")]))
    _apply(db)
    # 重複上場は東証（J-Quants）を正とし、相場表由来で上書きしない。
    # 業種表記も33業種正式名へ寄せる
    assert tuple(_stock(db, "1234").values()) == (
        "正式名称", "東証（プライム）", "証券、商品先物取引業")


def test_apply_quotation_priority_and_pro_labels(db):
    _clean_master(db)
    _seed_stock(db, "2345", "優先銘柄", "札証", "化学")
    _seed_stock(db, "3456", "プロ銘柄", "札証", "卸売業")
    _seed_stock(db, "4567", "上場直後銘柄", "東証")
    _seed_stock(db, "5678", "どこにも無い銘柄", "名証", "化学")
    _seed_jquants(db, [("9999", "無関係銘柄", "プライム", "化学")])
    _import(db, "名証", _nse_minimal("2345", "優先テスト", "ネクスト",
                                     "サービス業"))
    _import(db, "福証", _regional_text("福証", [
        "単独上場銘柄", "Q-Board銘柄", "小売業",
        _fse_row("2345", "優先テスト"),
        "Fukuoka PRO Market銘柄", "情報・通信業",
        _fse_row("3456", "Ｆ-プロテスト")]))
    _import(db, "札証", _regional_text("札証", [
        "単独上場銘柄", "アンビシャス銘柄", "化学",
        _sse_row("2345", "優先テスト"),
        "重複上場銘柄", "卸売業",
        _sse_row("3456", "プロテスト")]))
    _import(db, "東証", _tse_text([
        "内国株式", "グロース市場", "サービス業",
        _session_row("4567", "Ｇ－上場直後")]))
    _apply(db)
    # J-Quantsに無い銘柄は東証＞名証＞福証＞札証の優先で埋める
    assert tuple(_stock(db, "2345").values()) == (
        "優先銘柄", "名証（ネクスト）", "サービス業")
    assert tuple(_stock(db, "3456").values()) == (
        "プロ銘柄", "福証（PRO）", "情報・通信業")
    assert tuple(_stock(db, "4567").values()) == (
        "上場直後銘柄", "東証（グロース）", "サービス業")
    assert tuple(_stock(db, "5678").values()) == (
        "どこにも無い銘柄", "名証", "化学")


def test_apply_category_without_segment_or_industry(db):
    _clean_master(db)
    _seed_stock(db, "8951", "テスト投資法人", "東証")
    _seed_stock(db, "1306", "指数投信銘柄", "東証", "化学")
    _seed_stock(db, "9012", "出資銘柄", "東証", "化学")
    _seed_stock(db, "7630", "(株)壱番屋", "名証", "小売業")
    _seed_stock(db, "2345", "東証プロ銘柄", "東証")
    _seed_stock(db, "2222", "札証プロ銘柄", "札証")
    _seed_jquants(db, [("9999", "無関係銘柄", "プライム", "化学")])
    _import(db, "東証", TSE_TEXT)
    _import(db, "名証", NSE_TEXT)
    _import(db, "札証", SSE_TEXT)
    _apply(db)
    # 区分なしカテゴリは市場名のみ。REITの業種は「REIT」
    assert tuple(_stock(db, "8951").values()) == (
        "テスト投資法人", "東証", "REIT")
    # ETF系カテゴリは業種「ETF」へ寄せる（#651）
    assert tuple(_stock(db, "1306").values()) == (
        "指数投信銘柄", "東証", "ETF")
    # 業種が無いカテゴリでは既存業種を消さない
    assert tuple(_stock(db, "9012").values()) == (
        "出資銘柄", "東証", "化学")
    # 名証監理銘柄は区分・業種が拾えないので市場名のみ・業種は保持
    assert tuple(_stock(db, "7630").values()) == (
        "(株)壱番屋", "名証", "小売業")
    # PRO市場は短く「（PRO）」と表示する
    assert tuple(_stock(db, "2345").values()) == (
        "東証プロ銘柄", "東証（PRO）", "情報・通信業")
    assert tuple(_stock(db, "2222").values()) == (
        "札証プロ銘柄", "札証（PRO）", "サービス業")


# ------------------------------------------------------------------ 文書

def test_docs_describe_quotation_master():
    root = Path(__file__).resolve().parent.parent
    sources = (root / "docs" / "data-sources.md").read_text(
        encoding="utf-8")
    # 相場表から市場区分・業種・略称も取ることと、PRO市場の正式名称
    assert "相場表" in sources
    for formal in ("TOKYO PRO Market", "Fukuoka PRO Market",
                   "Sapporo PRO Frontier Market"):
        assert formal in sources
    assert "略称" in sources
    dictionary = (root / "docs" / "data-dictionary.md").read_text(
        encoding="utf-8")
    assert "quotation_master" in dictionary
