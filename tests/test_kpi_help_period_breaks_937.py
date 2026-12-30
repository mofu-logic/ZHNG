"""Issue #937 KPIカードの「？」文案の句点改行。

- 全17枚の「？」文案（CARD_DEFINITIONS の help）は、句点「。」の
  後ろで改行する。読点「、」では改行しない（#934 の読点改行の
  訂正）。文案の意味・語句は変えない。
- 末尾の句点の後ろに余分な改行は作らず、二重改行も作らない。
  既存の改行（年間配当予想（税引き前）の出典の前）は句点改行と
  重なるため、そのまま1つの改行として残る。
- 1文だけの文案には改行を足さない。
"""
import re

from app.core.kpi_cards import CARD_DEFINITIONS


def test_all_17_card_helps_break_after_every_period():
    assert len(CARD_DEFINITIONS) == 17
    for card in CARD_DEFINITIONS:
        help_text = card["help"]
        assert help_text.endswith("。"), (card["id"], help_text)
        # 読点では改行しない
        assert "、\n" not in help_text, (card["id"], help_text)
        # 末尾以外の句点の後ろは必ず改行
        assert not re.search(r"。(?!\n|$)", help_text), (
            card["id"], help_text)
        assert "\n\n" not in help_text, (card["id"], help_text)
        assert not help_text.endswith("\n"), (card["id"], help_text)
        # 改行の数は「句点の数 − 末尾の1つ」と一致する
        assert help_text.count("\n") == (
            help_text.count("。") - 1), (card["id"], help_text)


def test_existing_newline_and_wording_are_preserved():
    by_id = {c["id"]: c["help"] for c in CARD_DEFINITIONS}
    assert by_id["annual_dividend_before_tax"] == (
        "各銘柄の「1株配当（会社予想）× 保有株数」を合計した、"
        "1年分の配当の見込み額です。\n"
        "税金は引かれていない金額です。\n"
        "1株配当は会社予想です（出典：J-Quants、"
        "無料枠は12週間遅延のため、"
        "直近の修正開示は未反映の可能性があります）。")
    # 1文だけの文案には改行を足さない
    assert "\n" not in by_id["stock_evaluation_total"]
    assert "\n" not in by_id["profit_total"]
