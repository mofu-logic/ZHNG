"""Issue #912 タグの型に約定状態の色割り当てを定義する（ルール変更）。

約定状態タグはインパクトタグと同じバッジ形とし、注文中＝黄系、
一部約定＝青系、約定済＝緑系、取消済み＝灰色とする。緑（positive）は
数値の符号専用が原則のため、色の役割に約定状態の状態表示としての
例外を明記する。文字を併記し、色だけで伝えない。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_design_defines_status_tag_colors_and_green_exception():
    design = _read("DESIGN.md")
    assert "version: 2.2" in design.split("---")[1]
    assert "約定状態" in design
    # 色の役割の例外（緑＝符号専用の例外として状態表示を認める）
    assert "約定済" in design
    assert "状態表示" in design
    # タグの型の色割り当て
    for phrase in ("注文中は黄系", "一部約定は青系", "約定済は緑系",
                   "取消済みは灰色"):
        assert phrase in design
    # 背景トークン
    for token in ("status-pending-bg", "status-partial-bg",
                  "status-executed-bg"):
        assert token in design


def test_css_defines_status_tag_variations():
    css = _read("web", "app", "static", "app.css")
    assert ".tag.status-pending" in css
    assert "var(--color-status-pending-bg)" in css
    assert ".tag.status-partial" in css
    assert "var(--color-status-partial-bg)" in css
    assert ".tag.status-executed" in css
    assert "var(--color-positive)" in css
    assert "var(--color-status-executed-bg)" in css
    assert ".tag.status-cancelled" in css


def test_catalog_shows_status_tag_specimens():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    for cls, label in (("status-pending", "注文中"),
                       ("status-partial", "一部約定"),
                       ("status-executed", "約定済"),
                       ("status-cancelled", "取消済み")):
        assert f'class="tag {cls}">{label}<' in catalog
