"""Issue #966: 表示モード・タブ切り替えの View Transitions。

画面遷移（cross-document）だけでなく、タブ等による画面内の大きな
表示切り替え（保有銘柄一覧・購入候補の表示モード、注文と株式
イベントのタブ）にも same-document の View Transitions を
motion.page で適用する決まり（DESIGN.md 第8節）を固定する。
prefers-reduced-motion の利用者と未対応ブラウザでは即時切り替え。
"""
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASE_HTML = REPO_ROOT / "web" / "app" / "templates" / "base.html"
ORDERS_HTML = REPO_ROOT / "web" / "app" / "templates" / "orders.html"
CATALOG_HTML = (
    REPO_ROOT / "web" / "app" / "templates" / "component_catalog.html")
DESIGN_MD = REPO_ROOT / "DESIGN.md"
REVIEW_SKILL = (
    REPO_ROOT / ".agents" / "skills" / "review-checklist" / "SKILL.md")


def _read(path):
    return path.read_text(encoding="utf-8")


def test_design_rule_covers_in_page_large_switches():
    design = _read(DESIGN_MD)
    assert "画面内の大きな表示切り替え" in design
    assert "表示モード" in design.split("## 8. 動き")[1].split("## 9.")[0]
    # 小さな変更・専用の動きを持つものは対象外の線引き。
    section = design.split("## 8. 動き")[1].split("## 9.")[0]
    assert "対象外" in section
    assert "prefers-reduced-motion" in section


def test_shared_helper_wraps_start_view_transition():
    base = _read(BASE_HTML)
    assert "function withViewTransition(update)" in base
    assert "document.startViewTransition" in base
    # reduce の利用者には遷移させず即時切り替えにする。
    assert "prefers-reduced-motion: reduce" in base
    assert "matchMedia" in base


def test_display_mode_switch_uses_view_transition():
    # 銘柄一覧のモード切替はモードURLへのリンク遷移（#1015）。
    # cross-document の View Transitions（@view-transition）が効く。
    base = _read(BASE_HTML)
    assert "@view-transition { navigation: auto; }" in base
    tabs = _read(REPO_ROOT / "web" / "app" / "templates"
                 / "_stock_list_tabs.html")
    assert 'href="{{ m.path }}"' in tabs


def test_orders_tab_switch_uses_view_transition():
    orders = _read(ORDERS_HTML)
    assert "withViewTransition" in orders


def test_review_checklist_and_catalog_follow_rule():
    assert "画面内の大きな表示切り替え" in _read(REVIEW_SKILL)
    catalog = _read(CATALOG_HTML)
    tab_section = catalog.split("<h2>タブ</h2>")[1].split("<h2>")[0]
    assert "View Transitions" in tab_section
