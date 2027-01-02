"""Issue #1031 年間収入の「？」を見出しのすぐ隣に置く。

見出し行（.asset-section-head / .expense-section-head）は flex で、
「？」共通部品（.help）の margin-left: auto が効くと右端へ寄る。
見出し直後に置く既存の形（.pagehead / .attr-fields / .cell-flex /
.annual-panel-head の打ち消し）と同じく、見出し行では打ち消す。
マークアップの並び（見出し→「？」→説明文）と文言は変えない。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_section_head_help_is_not_pushed_to_right_edge():
    css = _read("web", "app", "static", "app.css")
    assert ".asset-section-head .help, .expense-section-head .help { margin-left: 0; }" in css


def test_income_heading_order_and_wording_unchanged():
    template = _read("web", "app", "templates", "income_section.html")
    head = template.split('<div class="section-body">')[0]
    assert head.index("<h2>年間収入</h2>") < head.index("help_tip(")
    assert head.index("help_tip(") < head.index("公的年金以外の収入の基礎値（手取り額）")
