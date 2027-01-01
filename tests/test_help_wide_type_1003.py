"""「？」吹き出し420px変種の型定義（#1003、DESIGN.md 2.1）。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_design_defines_help_wide_variant():
    design = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
    assert "version: 2.2" in design.split("---")[1]
    assert "420px" in design
    assert "明示指定" in design
    assert "KPIカードの説明と入力ヒントは" in design
