"""Issue #852: ページの副アクション（危険）ボタンの型新設（ルール変更）。

資産画面の保存バーの「削除」は表の行内（危険）の小サイズで、
隣の「上書き保存」（副アクション）より小さかった。モック比較の
結果、副アクション寸法＋赤枠・赤文字（変更後A'）で進めることが
決まったため、DESIGN.md のボタン属性表に型を新設し、部品見本と
画面仕様を合わせて、資産画面の保存バーに適用する。
AIスクリーニングのテンプレート削除と選択欄の高さは対象外。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def _button_section():
    design = _read("DESIGN.md")
    start = design.index("- **ボタン**")
    return design[start:design.index("- **行の並び替え操作", start)]


def test_design_version_bumped():
    design = _read("DESIGN.md")
    assert "version: 2.5" in design.split("---")[1]


def test_design_defines_page_sub_danger_button():
    section = _button_section()
    # 属性表に新しい型の行がある
    row = next(
        line for line in section.splitlines()
        if "ページの副アクション（危険" in line
    )
    # 副アクションと同じ寸法で、白背景・赤文字・赤枠
    assert "白背景" in row
    assert "赤文字（danger）" in row
    assert "赤枠（danger）" in row
    assert "font-size table" in row
    assert "padding 6px 14px" in row
    assert "rounded.md" in row
    # 行内（危険）の灰枠とは枠の色が違うことを区別できる
    assert "border-input" not in row


def test_css_subdangerbtn_is_sub_size_with_danger_frame_and_text():
    css = _read("web", "app", "static", "app.css")
    m = re.search(r"button\.subdangerbtn\s*\{([^}]*)\}", css)
    assert m, "button.subdangerbtn の定義が app.css に無い"
    body = m.group(1)
    assert "background: var(--color-surface)" in body
    assert "color: var(--color-danger)" in body
    assert "border: 1px solid var(--color-danger)" in body
    # 寸法は素の button（副アクションと共通）から継ぐため、
    # 小サイズの寸法を上書きしない
    assert "font-size" not in body
    assert "padding" not in body
    assert "border-radius" not in body


def test_assets_save_bar_delete_uses_sub_danger_button():
    html = _read("web", "app", "templates", "assets.html")
    m = re.search(r'<button[^>]*id="saved-asset-delete"[^>]*>', html)
    assert m
    assert 'class="subdangerbtn"' in m.group(0)
    assert "delbtn" not in m.group(0)


def test_catalog_has_sub_danger_button_specimen():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    start = catalog.index("<h2>ボタン</h2>")
    section = catalog[start:catalog.index("<h2>行の並び替え操作", start)]
    assert "ページの副アクション（危険）=.subdangerbtn" in section
    assert '<button type="button" class="subdangerbtn">' in section


def test_assets_screen_spec_mentions_sub_danger_button():
    spec = _read("docs", "screens", "assets.md")
    assert "「削除」はページの副アクション（危険）" in spec
    assert "「削除」は行内の危険ボタン" not in spec


def test_ai_screening_template_delete_uses_sub_danger_button():
    # #852 では対象外だったが、#1052 で高さの段（標準段）に
    # そろえるため副アクション（危険）にした
    html = _read("web", "app", "templates", "ai_screening.html")
    m = re.search(r'<button[^>]*id="screening-template-delete"[^>]*>', html)
    assert m
    assert 'class="subdangerbtn"' in m.group(0)
