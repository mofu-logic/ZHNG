"""Issue #882 大きめ入力欄の型定義をラベル横並びの実物に合わせる（ルール変更）。

横並びは「ラベルと入力欄が1行に収まる場合」（主アクションと
並べる場合と属性行を含む）、上置きは「ラベルが長い場合や
ヒントを入力欄の下に置く場合」とし、上置き見本は変種として
残す。画面の見え方自体は変えず、説明文だけを合わせる。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_design_defines_lg_field_label_placement():
    design = _read("DESIGN.md")
    front = design.split("---")[1]
    assert "version: 2.5" in front
    assert "updated: 2027-01-02" in front
    flat = "".join(design.split())
    assert "ラベルと入力欄が1行に収まる場合は横並び" in flat
    assert "主アクションと並べる場合と属性行を含む" in flat
    assert "ラベルが長い場合やヒントを入力欄の下に置く場合は上置き" in flat
    assert "グリッドに並べる場合は上置き" not in flat
    # 属性行の段落でもラベル横並びを明記する。
    assert "属性行の各項目はラベル横並び" in flat


def test_catalog_spec_follows_lg_field_label_placement():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    assert "ラベルと入力欄が1行に収まる場合" in catalog
    assert "主アクションと並べる場合と属性行を含む" in catalog
    assert "ラベルが長い場合やヒントを入力欄の下に置く場合" in catalog
    assert "グリッドに並べる場合" not in catalog
    # 上置き見本は変種として残す（横並び・上置き・属性行の見本がそろう）。
    assert "上置き見本は変種として残す" in catalog
    assert 'class="lg-field lg-field-row"' in catalog
    assert 'class="lg-field maxw-640"' in catalog
    assert 'class="attr-fields"' in catalog


def test_css_keeps_row_and_top_label_variants():
    css = _read("web", "app", "static", "app.css")
    # 上置き（既定）と横並び、属性行の横並びは現行のまま。
    assert ".lg-field { display: flex; flex-direction: column;" in css
    assert ".lg-field-row { flex-direction: row;" in css
    assert ".attr-fields .lg-field { flex-direction: row;" in css
    assert ".attr-fields .lg-field > label { white-space: nowrap; }" in css
