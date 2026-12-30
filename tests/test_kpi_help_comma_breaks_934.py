"""Issue #934 KPIカードの「？」文案の読点改行。

- 全17枚の「？」文案（CARD_DEFINITIONS の help）は、読点「、」の
  後ろで改行する。文案の意味・語句は変えない。
- 既存の改行（年間配当予想（税引き前）の出典の前）は残し、
  二重改行や末尾の余分な改行は作らない。
- 読点の無い文案はそのまま（改行を足さない）。
"""
import re

from app.core.kpi_cards import CARD_DEFINITIONS


def test_all_17_card_helps_break_after_every_comma():
    assert len(CARD_DEFINITIONS) == 17
    for card in CARD_DEFINITIONS:
        help_text = card["help"]
        # 読点の後ろは必ず改行（末尾の読点は無い前提も含めて固定）
        assert not re.search(r"、(?!\n)", help_text), (
            card["id"], help_text)
        assert "\n\n" not in help_text, (card["id"], help_text)
        assert not help_text.endswith("\n"), (card["id"], help_text)
        # 改行の数は「読点の数＋もともとの改行の数」と一致する
        # （年間配当予想（税引き前）だけ出典の前に既存の改行がある）
        existing = 1 if card["id"] == "annual_dividend_before_tax" else 0
        assert help_text.count("\n") == (
            help_text.count("、") + existing), (card["id"], help_text)


def test_existing_newline_and_wording_are_preserved():
    by_id = {c["id"]: c["help"] for c in CARD_DEFINITIONS}
    assert by_id["annual_dividend_before_tax"] == (
        "各銘柄の「1株配当（会社予想）× 保有株数」を合計した、\n"
        "1年分の配当の見込み額です。税金は引かれていない金額です。\n"
        "1株配当は会社予想です（出典：J-Quants、\n"
        "無料枠は12週間遅延のため、\n"
        "直近の修正開示は未反映の可能性があります）。")
    # 読点の無い文案には改行を足さない
    assert "\n" not in by_id["evaluation_total"]
    assert "\n" not in by_id["annual_distribution"]
