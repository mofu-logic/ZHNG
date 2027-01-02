"""Issue #1047 全画面の「？」吹き出しの句点改行（全体見直し）。

DESIGN.md 2.4 の定義: 「？」吹き出しの説明文は、幅や置き場所に
よらず句点「。」ごとに改行する。括弧・引用の中の句点では改行
しない。テンプレート内の help_tip リテラル全件を棚卸しして固定し、
漏れの再発を防ぐ。KPIカードの説明は #937 のテストが固定する。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"

OPENERS = "（「『"
CLOSERS = "）」』"


def _bad_breaks(text):
    """句点の後ろに改行が無い箇所（括弧・引用の中を除く）を返す。"""
    bad = []
    depth = 0
    for i, ch in enumerate(text):
        if ch in OPENERS:
            depth += 1
        elif ch in CLOSERS:
            depth = max(0, depth - 1)
        elif ch == "。" and depth == 0:
            rest = text[i + 1:]
            # 閉じ括弧・引用符が続く場合はその後ろで改行する
            j = 0
            while j < len(rest) and rest[j] in CLOSERS:
                j += 1
            if j < len(rest) and rest[j] not in "\nと":
                bad.append(text[max(0, i - 15):i + 16])
    return bad


def test_all_help_tip_literals_break_at_each_period():
    total = 0
    offenders = []
    for path in sorted(TEMPLATES.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"help_tip\(\"(.*?)\"(?=\s*[,\)])", text, re.S):
            total += 1
            tip = m.group(1).replace("\n", "\n")
            for bad in _bad_breaks(tip):
                line = text[:m.start()].count("\n") + 1
                offenders.append(f"{path.name}:{line} …{bad}…")
    # 棚卸しが空振りしていないこと（リテラル38件、2027-01-02時点）
    assert total >= 38, total
    assert offenders == [], "句点改行が漏れている「？」:\n" + "\n".join(offenders)
