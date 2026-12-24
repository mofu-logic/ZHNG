"""画面切り替えの View Transitions（#712）の構造テスト。

DESIGN.md 第8節の決定（画面切り替えは View Transitions で行い、
0.3秒程度で終わる）を、共通スタイルシート app.css の形として
固定する。cross-document の宣言は
prefers-reduced-motion: no-preference の内側にだけ置き、
reduce の利用者には有効にしない（レビューチェックリスト
「モダンWeb」の View Transitions の型）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"
DESIGN_MD = REPO_ROOT / "DESIGN.md"


def _css():
    return APP_CSS.read_text(encoding="utf-8")


def _no_preference_block(css):
    m = re.search(
        r"@media \(prefers-reduced-motion: no-preference\) \{", css
    )
    assert m, (
        "prefers-reduced-motion: no-preference のブロックがありません"
        "（View Transitions はその内側にだけ置く決まり）"
    )
    depth = 1
    i = m.end()
    while i < len(css) and depth:
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
        i += 1
    return css[m.end():i - 1]


def test_design_spec_line_exists():
    design = DESIGN_MD.read_text(encoding="utf-8")
    # 値の正はフロントマター motion.page（#704）。本文はトークン参照。
    assert "画面切り替えは View Transitions で行い" in design
    assert "motion.page" in design


def test_motion_page_token_is_0_3s():
    css = _css()
    root = re.search(r":root \{([^}]*)\}", css).group(1)
    assert "--motion-page: 0.3s;" in root, (
        "画面切り替えの長さのトークン --motion-page: 0.3s が"
        ":root にありません"
    )


def test_view_transition_declared_inside_no_preference():
    css = _css()
    block = _no_preference_block(css)
    assert re.search(r"@view-transition \{\s*navigation: auto;\s*\}", block), (
        "cross-document の @view-transition { navigation: auto; } が"
        "no-preference ブロック内にありません"
    )
    # 宣言はこの1か所だけ（外側に置くと reduce でも有効になる）。
    assert css.count("@view-transition") == 1


def test_view_transition_duration_is_motion_page():
    block = _no_preference_block(_css())
    for pseudo in ("::view-transition-old(root)",
                   "::view-transition-new(root)"):
        assert pseudo in block, f"{pseudo} の指定がありません"
    assert "animation-duration: var(--motion-page);" in block, (
        "遷移の長さが --motion-page（0.3s）に固定されていません"
    )
