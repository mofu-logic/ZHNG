"""Issue #679: 数値フィルタの上限・下限を1つの枠に収める部品。

ルールの変更が目的の Issue として、DESIGN.md の部品目録（フィルタの
項）と部品見本（component_catalog.html のフィルタ節）に、2行で1つの
枠（チップ）に収める形を追加する。1行目は「項目名（単位）　上限：
[数値入力]」、2行目は右寄せで「下限：[数値入力]」とし、項目名を
独立した行にしない（3行にしない）。画面への適用は別 Issue（#680）
で、フィルタの意味・サーバ側は変えない。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"


def _read(path):
    return path.read_text(encoding="utf-8")


def _catalog_filter_section(html):
    start = html.index("<h2>フィルタ</h2>")
    end = html.index("<h2>ボタン</h2>", start)
    return html[start:end]


def test_design_catalogues_numeric_range_filter():
    design = _read(REPO_ROOT / "DESIGN.md")
    # 旧ルール（下限／上限をそれぞれ1項目）は置き換える
    assert "数値フィルタの下限／上限は、それぞれ1項目として並べる" not in design
    # 合意した形: 2行で1つの枠、1行目に項目名（単位）と上限、
    # 2行目は右寄せで下限、項目名を独立した行にしない
    assert "数値フィルタの上限・下限は、2行で1つの枠（チップ）に収める" in design
    assert "1行目は「項目名（単位）　上限：[数値入力]」" in design
    assert "2行目は右寄せで「下限：[数値入力]」" in design
    assert "項目名を独立した行にしない（3行にしない）" in design
    # 実装クラスとの対応を目録に書く
    assert ".filter-range" in design
    assert ".filter-row-end" in design


def test_catalog_shows_numeric_range_example_in_two_rows():
    catalog = _read(TEMPLATES / "component_catalog.html")
    section = _catalog_filter_section(catalog)
    # 注記も新しい形に追随する
    assert "それぞれ1項目として並べ" not in section
    assert "数値フィルタの上限・下限は2行で1つの枠（チップ）に収めます" in section
    # 実物: 配当利回り（%）の上限・下限が1つの枠に2行で並ぶ
    chip = re.search(
        r'<div class="filter-item filter-range">(.*?)</div>\s*'
        r'<button type="button" id="catalog-filter-clear">'
        r'フィルタをクリア</button>\s*</form>',
        section, re.DOTALL)
    assert chip, "数値範囲フィルタの実物が部品見本にない"
    rows = re.findall(r'<div class="filter-row[^"]*">', chip.group(1))
    assert len(rows) == 2, "枠の中は2行（項目名の独立行を作らない）"
    body = chip.group(1)
    # 1行目: 項目名（単位）と上限の数値入力
    first, second = body.split('class="filter-row filter-row-end"')
    assert "配当利回り（%）" in first
    assert re.search(r'上限：<input type="number"', first)
    # 2行目: 右寄せ行に下限の数値入力だけ（項目名を繰り返さない）
    assert re.search(r'下限：<input type="number"', second)
    assert "配当利回り" not in second


def test_css_defines_range_rows_on_existing_filter_types():
    css = _read(REPO_ROOT / "web" / "app" / "static" / "app.css")
    # 既存の .filters / .filter-item / .filter-row の型に沿った最小追加
    assert ".filters .filter-row-end { justify-content: flex-end; }" in css
    assert ".filters .filter-range input[type=\"number\"] { width: 80px; }" in css
