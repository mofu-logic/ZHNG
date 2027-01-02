"""Issue #1047 年間収入の「？」吹き出しの句点改行。

年間収入節見出しの説明（420px幅変種、#1036）は7文が改行なしで
続いていた。同じ420px変種の年次推移・株価推移・資産の推移や
KPIカード（#937）と同じく、句点「。」ごとに改行する。
文言・位置・幅は変えない（改行を除くと従来文と一致する）。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SENTENCES = [
    "公的年金以外の収入を、手取り額で入力します。",
    "税金・社会保険は「費用と税金」画面で持ちます。",
    "配当を収入に入れる場合、資産推移グラフの運用利回りにも配当の分が含まれていると、同じ収入を二重に数えることになります。",
    "その場合は運用利回りを配当を除いた分に下げるなど、どちらか一方で数えてください。",
    "配当・分配金の上昇率は、この画面の「年ごとの年間収入」グラフの見え方だけに使い、入力した値はこのブラウザに保存されて次回も表示されます。",
    "資産推移グラフへの引き継ぎはされません。",
    "資産推移グラフでは、組み合わせの前提で改めて設定します。",
]


def _heading_tip():
    template = (ROOT / "web" / "app" / "templates" / "income_section.html").read_text(
        encoding="utf-8"
    )
    head = template.split("<div class=\"section-body\">")[0]
    m = re.search(r"help_tip\(\"(.*?)\"(?=\s*[,\)])", head, re.S)
    assert m, "年間収入見出しの help_tip が見つかりません"
    return head, m.group(1)


def test_income_heading_help_breaks_at_each_period():
    _head, tip = _heading_tip()
    assert tip.split("\n") == SENTENCES


def test_income_heading_help_wording_and_wide_unchanged():
    head, tip = _heading_tip()
    # 改行を除くと従来の文言と一致し、末尾に余分な改行は無い
    assert tip.replace("\n", "") == "".join(SENTENCES)
    assert not tip.endswith("\n")
    assert "tip_right=true, wide=true" in head
