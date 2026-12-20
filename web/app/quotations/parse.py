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

市場ごとの実装は parse_session（東証・福証・札証）と
parse_nagoya（名証）、共通部は parse_common に分かれている。
このモジュールは入口 parse_quotations と、利用側が使う公開名
（MARKETS、QuotationRow）の再エクスポートだけを持つ。
"""
from app.quotations.parse_common import MARKETS, QuotationRow, _extract_date
from app.quotations.parse_nagoya import _parse_nagoya
from app.quotations.parse_session import _parse_session_market

__all__ = ["MARKETS", "QuotationRow", "parse_quotations"]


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
