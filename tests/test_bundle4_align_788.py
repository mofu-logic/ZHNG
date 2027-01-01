"""Issue #788 束4: 決まった型へ既存画面を寄せる（判断7件）。

- 費用画面の分類節の枠を外し、資産・費用とも枠なし
  （見出し＋インデントした中身。設定画面KPIの表記が正）
- サマリーの銘柄名リンク3か所を別タブ・銘柄詳細へ統一
- 既存エラー表示をインラインエラー案B（枠＋薄赤地）へ寄せる
- グラフ幅を画面幅に合わせ、最小1280pxとする
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"


def _template(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _css_rule(css, selector):
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return match.group(1) if match else ""


def test_expense_section_has_no_frame():
    css = APP_CSS.read_text(encoding="utf-8")
    rule = _css_rule(css, ".expense-section")
    for frame in ("background", "border", "border-radius", "padding"):
        assert frame not in rule, (frame, rule)
    # 節の構造（見出し＋section-body）は資産画面と同じ形のまま。
    expenses = _template("expenses.html")
    assert 'class="expense-section"' in expenses
    assert 'class="section-body"' in expenses


def test_summary_stock_name_links_open_detail_in_new_tab():
    summary = _template("summary.html")
    # 銘柄名は name_link マクロで描く（統一仕様）。サマリーの
    # 銘柄名6か所（騰落・配当変化・ニュース・取得失敗・到達候補・
    # 優待期限）すべてがマクロ経由で別タブ・銘柄詳細へ開く。
    assert summary.count("name_link(") == 6, summary.count("name_link(")


def test_existing_error_displays_use_inline_error():
    # 保存失敗・操作失敗の表示先はすべて .inline-error（案B）。
    for name in ("ai_screening.html", "assets.html", "expenses.html",
                 "settings.html", "stock_detail.html", "summary.html",
                 "candidates.html", "dashboard.html", "_benefit_editor.html",
                 "orders.html"):
        text = _template(name)
        assert "preview-err" not in text, name
        assert 'class="save-error"' not in text, name
    for name, element_id in (
            ("ai_screening.html", "screening-error"),
            ("assets.html", "assets-save-error"),
            ("expenses.html", "expenses-save-error"),
            ("settings.html", "settings-save-error-general"),
            ("stock_detail.html", "judgment-save-error"),
            ("stock_detail.html", "ai-consult-error"),
            ("summary.html", "ir-check-error")):
        text = _template(name)
        tag = re.search(
            rf'<div[^>]*id="{element_id}"[^>]*>', text).group(0)
        assert "inline-error" in tag, (name, tag)
    # 銘柄名解決の失敗表示（JS生成）も同じ型。候補登録は共通部品。
    for name in ("_candidate_register.html", "dashboard.html",
                 "orders.html"):
        assert "errSpan.className = 'inline-error'" in _template(name), name
    # 設定画面の赤文字インラインスタイルは残らない。
    assert "color:var(--color-danger)" not in _template("settings.html")


def test_inline_error_empty_container_is_hidden():
    css = APP_CSS.read_text(encoding="utf-8")
    # 空の表示先（資産・費用の保存エラー等）が空の枠として
    # 見えないこと。
    assert re.search(r"\.inline-error:empty\s*\{[^}]*display:\s*none",
                     css)
    # 案Bの見た目（枠＋薄赤地）は既存定義のまま。
    rule = _css_rule(css, ".inline-error")
    assert "border: 1px solid var(--color-danger)" in rule
    assert "background: var(--color-impact-high-bg)" in rule
    # 旧方式のクラス定義は残らない。
    assert ".preview-err" not in css


def test_industry_chart_width_follows_screen_with_minimum():
    summary = _template("summary.html")
    assert 'style="width:1280px' not in summary
    assert re.search(
        r'<div class="chart-box">\s*<canvas id="industry-value-chart">',
        summary)
    css = APP_CSS.read_text(encoding="utf-8")
    rule = _css_rule(css, ".chart-box")
    assert "width: 100%" in rule, rule
    assert "min-width: 1280px" in rule, rule
    # 狭い画面では横スクロールで受ける容器が外側にある。
    assert 'class="chart-scroll"' in summary
