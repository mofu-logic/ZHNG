"""保有銘柄一覧の重複宣言（#721）の回帰テスト。

dashboard.html は _investment_trusts_section.html を含むため、
両方のスクリプトがトップレベルで同じ名前を宣言すると後ろ側の
スクリプト全体が SyntaxError で実行されず、保有銘柄の追加・
インポートの配線が死ぬ（importDialog / importForm /
importRunBtn が重なっていた）。宣言名が重ならないことを固定する。
"""
import re
from collections import Counter
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "web" / "app" / "templates"


def test_top_level_names_do_not_collide():
    names = []
    for name in ("dashboard.html", "_investment_trusts_section.html"):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        names += re.findall(r"^  (?:const|let) (\w+)", text, re.M)
    dup = [n for n, c in Counter(names).items() if c > 1]
    assert dup == [], f"重複宣言: {dup}"
