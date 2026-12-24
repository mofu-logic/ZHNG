"""Issue #669: AIスクリーニングのフィルタを表の外のチップ形にする。

保有銘柄一覧・購入候補と同じく、フィルタは表の外でツールバー行の
上にチップ形（.filters）で並べ、「フィルタをクリア」はフィルタの
並びの最後に置く。DESIGN.md・部品見本・画面仕様の表内フィルタの
許容も取り除く。フィルタ項目・カラム・実行の仕様は変えない
（項目の振る舞いは tests/test_ai_screening_667.py が固定する）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"

FILTER_IDS = [
    "sf-category", "sf-policy-checks", "sf-industry",
    "sf-price-min", "sf-price-max",
    "sf-yield-min", "sf-yield-max",
    "sf-benefit-yield-min", "sf-benefit-yield-max",
    "sf-per-min", "sf-per-max",
    "sf-pbr-min", "sf-pbr-max",
    "sf-equity-min", "sf-equity-max",
    "sf-market-cap-min", "sf-market-cap-max",
    "sf-benefit", "sf-record-month", "sf-clear",
]


def _read(path):
    return path.read_text(encoding="utf-8")


def _filters_segment(html):
    start = html.index('class="filters"')
    end = html.index('class="tbltoolbar"', start)
    return html[start:end]


def test_filters_are_chips_above_toolbar_outside_table():
    html = _read(TEMPLATES / "ai_screening.html")
    # 並び: フィルタ（チップ形）→ ツールバー行 → 表
    assert (html.index('class="filters"')
            < html.index('class="tbltoolbar"')
            < html.index('id="ai-screening-table"'))
    segment = _filters_segment(html)
    positions = [segment.index(f'id="{fid}"') for fid in FILTER_IDS]
    assert positions == sorted(positions), "フィルタ項目の並びが変わっている"
    # 表の中にフィルタを置かない
    table = re.search(
        r'<table[^>]*id="ai-screening-table".*?</table>',
        html, re.DOTALL).group(0)
    assert "table-filter-row" not in html
    assert 'id="sf-' not in table
    assert "フィルタをクリア" not in table


def test_clear_button_follows_outside_filter_pattern():
    html = _read(TEMPLATES / "ai_screening.html")
    segment = _filters_segment(html)
    # 保有銘柄一覧・購入候補と同じく、素のボタンで並びの最後
    assert '<button type="button" id="sf-clear">フィルタをクリア</button>' \
        in segment


def test_policy_filter_is_composite_chip_like_dashboard():
    html = _read(TEMPLATES / "ai_screening.html")
    segment = _filters_segment(html)
    assert 'class="filter-item"' in segment
    assert segment.count('class="filter-row"') == 2
    assert '<span class="filter-row-label">選び方</span>' in segment
    assert '<span class="filter-row-label">方針</span>' in segment
    assert 'name="sf-policy-match" value="any" checked' in segment
    assert 'name="sf-policy-match" value="all"' in segment


def test_numeric_filters_are_labelled_min_max_chips():
    html = _read(TEMPLATES / "ai_screening.html")
    segment = _filters_segment(html)
    for label in (
            "区分", "業種", "優待", "権利確定月",
            "現在値 下限", "現在値 上限",
            "配当利回り 下限（%）", "配当利回り 上限（%）",
            "優待込み利回り 下限（%）", "優待込み利回り 上限（%）",
            "PER 下限", "PER 上限", "PBR 下限", "PBR 上限",
            "自己資本比率 下限（%）", "自己資本比率 上限（%）",
            "時価総額 下限（百万円）", "時価総額 上限（百万円）"):
        assert label in segment, label


def test_design_catalog_and_screen_spec_drop_in_table_filter():
    design = _read(REPO_ROOT / "DESIGN.md")
    assert "表の中（見出し行の下のフィルタ行）" not in design
    assert "フィルタは表の外" in design
    catalog = _read(TEMPLATES / "component_catalog.html")
    assert "table-filter-row" not in catalog
    assert "表の中（見出し行の下のフィルタ行）" not in catalog
    spec = _read(REPO_ROOT / "docs" / "screens" / "ai-screening.md")
    assert "フィルタ行" not in spec
    css = _read(REPO_ROOT / "web" / "app" / "static" / "app.css")
    assert ".table-filter-row" not in css
