"""Issue #892: 大きめ入力欄の属性行の型定義。

DESIGN.md に属性行（属性見出し列84px・入力欄の固定幅上限・
短縮ラベル・ヒントは「？」・ボタン群は右寄せにしない）が定義
され、app.css のクラスと部品見本の実物がそれに追随すること。
"""
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read(rel):
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_design_defines_attribute_row():
    design = "".join(_read("DESIGN.md").split())
    assert "属性行" in design
    assert "属性見出し列（84px）" in design
    for width in ("80px", "90px", "130px", "190px", "220px", "200px"):
        assert width in design
    assert "短縮してよく" in design
    assert "「？」（ツールチップ）に寄せる" in design
    assert "ボタン群は右寄せに" in design


def test_css_has_attribute_row_classes():
    css = _read("web/app/static/app.css")
    assert ".attr-row { display: grid; grid-template-columns: 84px 1fr;" in css
    assert ".attr-head {" in css
    assert ".attr-fields { display: flex; flex-wrap: wrap;" in css
    # ボタン群は右寄せにしない（margin-left: auto を付けない）。
    assert ".attr-btns { display: flex; flex-wrap: wrap; gap: 8px; }" in css
    for cls, width in (("input-w80", "80px"), ("input-w90", "90px"),
                       ("input-w130", "130px"), ("input-w190", "190px"),
                       ("input-w200", "200px"), ("input-w220", "220px")):
        assert f".{cls} {{ width: {width}; flex: 0 1 {width}; }}" in css


def test_catalog_shows_attribute_row_specimen(client):
    html = client.get("/component-catalog").text
    assert 'class="attr-row"' in html
    assert 'class="attr-head">組み合わせ<' in html
    assert 'class="attr-head">運用<' in html
    assert "input-w220" in html
    assert "input-w80" in html
    assert "ヒントは入力欄の下ではなく「？」に寄せます。" in html
