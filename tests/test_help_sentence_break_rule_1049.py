"""Issue #1049 「？」吹き出しの句点改行のルール化（DESIGN.md 2.4）。

- 句点改行の対象は「？」吹き出し全般（幅や置き場所によらない）。
- 表内の軽量なメモ（300px）と表のセルは対象外のまま。
- 括弧・引用の中の句点では改行しない。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESIGN = (ROOT / "DESIGN.md").read_text(encoding="utf-8")


def _tooltip():
    return DESIGN.split("- **ツールチップ**：")[1].split("\n- **")[0]


def test_design_version_is_2_4():
    assert "version: 2.4" in DESIGN.split("---")[1]


def test_sentence_breaks_apply_to_help_tooltips_in_general():
    tooltip = "".join(_tooltip().split())
    assert "「？」吹き出しの説明文は" in tooltip
    assert "句点「。」ごとに改行" in tooltip
    # 括弧・引用の中の句点では改行しない
    assert "括弧・引用の中の句点では改行しない" in tooltip
    # 軽量なメモと表のセルは対象外のまま
    assert "軽量なメモ（300px）と表のセルの表示は変えない" in tooltip
