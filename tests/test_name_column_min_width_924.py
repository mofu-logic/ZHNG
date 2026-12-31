"""Issue #924 銘柄名列とファンド名列に最小幅280pxを適用する。

型は #923 で DESIGN.md に定義済み（名前列の最小幅280px、折り返し
なしにはしない）。銘柄名列のある全表と投資信託のファンド列に
.name-col を付け、app.css で最小幅を効かせる。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_css_defines_name_column_min_width():
    css = _read("web", "app", "static", "app.css")
    m = re.search(r"\.name-col\s*\{([^}]*)\}", css)
    assert m, "app.css must define .name-col"
    assert "min-width: 280px" in m.group(1)
    # 折り返しなしにはしない（最小幅の中では折り返してよい）。
    assert "white-space: nowrap" not in m.group(1)


def test_every_name_header_has_name_col():
    """銘柄名・ファンド・銘柄（コード＋名前）の見出しは全て .name-col。"""
    offenders = []
    found = 0
    for path in sorted(TEMPLATES.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"<th\b([^>]*)>(銘柄名|ファンド|銘柄)</th>", text):
            if "kv-head" in m.group(1):
                continue  # 項目・値表の見出しは名前列ではない
            found += 1
            if "name-col" not in m.group(1):
                offenders.append(f"{path.name}: {m.group(0)}")
    # 保有・購入候補の見出しは列定義から描く（#956）。
    assert found >= 15, found
    cols = _read("web", "app", "core", "list_columns.py")
    assert cols.count('css="name-col"') == 2
    assert not offenders, offenders


def test_name_cells_have_name_col():
    """行側の名前セルにも .name-col を付ける（部分更新でも効く形）。"""
    expected = {
        "dashboard_rows.html": 1,
        "investment_trusts_rows.html": 1,
        "candidates_rows.html": 1,
        "ai_screening_rows.html": 1,
        "orders_buys_rows.html": 1,
        "orders_sales_rows.html": 1,
        "orders_stock_events_rows.html": 1,
        "benefit_memos_rows.html": 1,
        "component_catalog_rows.html": 1,
        "summary.html": 5,
        "benefit_memos.html": 1,
        "component_catalog.html": 4,
    }
    for name, count in expected.items():
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        actual = len(re.findall(r'<td[^>]*class="[^"]*name-col', text))
        assert actual >= count, (name, actual, count)
