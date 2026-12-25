"""Issue #680: AIスクリーニングの数値フィルタへ上限・下限1枠の部品を適用する。

部品目録・部品見本（#679）の `.filter-item.filter-range` の実物を写し、
数値フィルタ7項目を2行1枠にする。1行目は「項目名（単位）　上限：
[数値入力]」、2行目は右寄せで「下限：[数値入力]」とし、単位の無い
項目（現在値・PER・PBR）は項目名のみとする。フィルタの項目・意味・
入力欄のid（sf-*-min / sf-*-max）・サーバ側絞り込み・JSの参照は
変えない（振る舞いは tests/test_ai_screening_667.py が固定する）。
入力欄の幅は部品CSS（.filter-range input）側に寄せ、インライン
style は外す。アクセシブルな名前は aria-label に項目名込みで付ける。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"

# (1行目の項目名（単位）, 入力欄idの接頭辞) を画面の並び順で
NUMERIC_RANGES = [
    ("現在値", "sf-price"),
    ("配当利回り（%）", "sf-yield"),
    ("優待込み利回り（%）", "sf-benefit-yield"),
    ("PER", "sf-per"),
    ("PBR", "sf-pbr"),
    ("自己資本比率（%）", "sf-equity"),
    ("時価総額（百万円）", "sf-market-cap"),
]


def _read(path):
    return path.read_text(encoding="utf-8")


def _filters_segment(html):
    start = html.index('class="filters"')
    end = html.index('class="tbltoolbar"', start)
    return html[start:end]


def _range_chips(segment):
    return re.findall(
        r'<div class="filter-item filter-range">(.*?)</div>\s*</div>',
        segment, re.DOTALL)


def test_numeric_filters_are_two_row_range_chips():
    html = _read(TEMPLATES / "ai_screening.html")
    segment = _filters_segment(html)
    chips = _range_chips(segment)
    assert len(chips) == len(NUMERIC_RANGES), \
        "数値フィルタ7項目が上限・下限1枠になっていない"
    for chip, (label, prefix) in zip(chips, NUMERIC_RANGES):
        rows = re.findall(r'<div class="filter-row[^"]*">', chip)
        assert len(rows) == 2, f"{label}: 枠の中は2行"
        first, second = chip.split('class="filter-row filter-row-end"')
        # 1行目: 項目名（単位）と上限の数値入力（部品見本の実物どおり）
        assert f"<span>{label}</span>" in first, label
        # value は保存フィルタの復元（#760）
        assert (
            f'<label>上限：<input type="number" id="{prefix}-max" '
            f'step="any" aria-label="{label}上限" value="'
        ) in first, label
        # 2行目: 右寄せ行に下限の数値入力だけ（項目名を繰り返さない。
        # aria-label の項目名はアクセシブルな名前なので除いて見る）
        assert (
            f'<label>下限：<input type="number" id="{prefix}-min" '
            f'step="any" aria-label="{label}下限" value="'
        ) in second, label
        visible_second = re.sub(r'aria-label="[^"]*"', "", second)
        assert label not in visible_second, label
        assert "<span>" not in second, label


def test_numeric_filter_ids_and_js_references_are_unchanged():
    html = _read(TEMPLATES / "ai_screening.html")
    segment = _filters_segment(html)
    for _label, prefix in NUMERIC_RANGES:
        assert segment.count(f'id="{prefix}-min"') == 1, prefix
        assert segment.count(f'id="{prefix}-max"') == 1, prefix
    # JS は接頭辞に -min / -max を付けて参照する形のまま
    for prefix in ("sf-price", "sf-yield", "sf-benefit-yield", "sf-per",
                   "sf-pbr", "sf-equity", "sf-market-cap"):
        assert f"'{prefix}'" in html, prefix


def test_numeric_filter_width_comes_from_component_css():
    html = _read(TEMPLATES / "ai_screening.html")
    segment = _filters_segment(html)
    # インラインの幅指定は部品CSS側へ寄せて外す
    assert 'style="width:80px"' not in segment
    css = _read(REPO_ROOT / "web" / "app" / "static" / "app.css")
    assert '.filters .filter-range input[type="number"] { width: 80px; }' \
        in css
    # 旧形（下限／上限をそれぞれ1項目）のラベルは残らない
    for label in ("現在値 下限", "現在値 上限",
                  "配当利回り 下限（%）", "配当利回り 上限（%）",
                  "優待込み利回り 下限（%）", "優待込み利回り 上限（%）",
                  "PER 下限", "PER 上限", "PBR 下限", "PBR 上限",
                  "自己資本比率 下限（%）", "自己資本比率 上限（%）",
                  "時価総額 下限（百万円）", "時価総額 上限（百万円）"):
        assert label not in segment, label
