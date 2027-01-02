"""Issue #1036 年間収入の「？」を長い幅（420px）のタイプにする。

年間収入節見出しの説明は長文のため、既存の長い説明用420px変種
（help_tip の wide 明示指定、DESIGN.md 2.1）を適用する。対象は
見出しの「？」1か所だけで、文言・位置は変えない。上昇率の
入力ヒント2件は対象外で通常幅のまま。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _template():
    return (ROOT / "web" / "app" / "templates" / "income_section.html").read_text(
        encoding="utf-8"
    )


def test_income_heading_help_uses_wide_variant():
    head = _template().split("<div class=\"section-body\">")[0]
    assert "tip_right=true, wide=true" in head


def test_only_heading_help_is_wide_and_wording_unchanged():
    template = _template()
    # 上昇率の入力ヒント2件には wide を付けない
    assert template.count("wide=true") == 1
    head = template.split("<div class=\"section-body\">")[0]
    assert head.index("<h2>年間収入</h2>") < head.index("help_tip(")
    assert head.index("help_tip(") < head.index("公的年金以外の収入の基礎値（手取り額）")
    assert "公的年金以外の収入を、手取り額で入力します。" in head
