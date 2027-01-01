"""「？」吹き出しの長い文言用420px変種（#1004）の仕様テスト。

仕様（合意済み、DESIGN.md 2.1）:
- 通常の「？」は270px、画面・節全体の説明で概ね150字超の長い文言は
  420px変種。適用は文字数の自動判定ではなく help_tip の wide 明示指定。
- KPIカードの説明・入力ヒントは対象外で270pxのまま。
- 狭い画面では最大幅指定で画面幅内に収める。
実ブラウザでの幅切り替えは tests_e2e/test_help_tooltip_wide_1004.py。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"
APP_CSS = ROOT / "web" / "app" / "static" / "app.css"

# 150字超の画面・節説明（実コードで数えた選定結果）。
WIDE_CALLS = {
    "data.html": 1,                      # データ更新 約612字
    "_asset_history_section.html": 1,    # 資産の推移 290字
    "_price_history_section.html": 1,    # 株価推移 198字
    "_annual_trend_section.html": 4,     # 直近の指標253・総還元174・安全性233・PBR183字
    "component_catalog.html": 2,         # 部品見本（表内600px見本＋420px見本）
}


def _render(call, tip="長い説明の見本です。"):
    from app.templating import templates
    tmpl = templates.env.from_string(
        '{% from "_macros.html" import help_tip %}{{ ' + call + " }}"
    )
    return tmpl.render(tip=tip).strip()


def test_wide_macro_renders_tip_wide_class():
    out = _render("help_tip(tip, tip_right=true, wide=true)")
    assert out == (
        '<span class="help tip-right tip-wide" tabindex="0" '
        'data-tip="長い説明の見本です。" '
        'aria-describedby="tooltip-popover">?</span>'
    ), out


def test_normal_macro_unchanged():
    assert 'class="help"' in _render("help_tip(tip)")
    assert "tip-wide" not in _render("help_tip(tip, tip_right=true)")


def test_css_wide_variant_is_420px_with_max_width():
    css = APP_CSS.read_text(encoding="utf-8")
    m = re.search(r"#tooltip-popover\.tip-help-wide \{([^}]*)\}", css)
    assert m, "#tooltip-popover.tip-help-wide のスタイルがありません"
    assert "width: 420px" in m.group(1)
    base = re.search(r"#tooltip-popover \{([^}]*)\}", css)
    assert "width: 270px" in base.group(1)
    assert "max-width: calc(100vw - 16px)" in base.group(1)


def test_shared_script_toggles_wide_class():
    base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert "tip-help-wide" in base
    assert "classList.contains('tip-wide')" in base


def test_wide_applied_only_to_selected_sites():
    for name, count in WIDE_CALLS.items():
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert text.count("wide=true") == count, name
    # KPIカード（summary）・入力ヒント（orders の種別・資産推移グラフの
    # 属性行）・150字以下の画面説明には付けない。購入候補の見出し
    # ヘルプ自体は #1021 で外した。
    for name in ("summary.html", "dashboard.html", "candidates.html",
                 "orders.html", "ai_screening.html",
                 "asset_trend_graph.html", "benefit_memos.html",
                 "stock_detail.html"):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert "wide=true" not in text, name
