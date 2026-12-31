"""S5 本体（#441）: ネイティブ <dialog> 移行の構造テスト。

共通基盤（base.html の showDialog とフォーム用ダイアログの殻）と
app.css のダイアログ型が、標準要素 <dialog> + showModal() を使う
形になっていることを固定する。画面ごとの静的・動的ダイアログは
画面ごとの PR で移行し、このファイルへ対象を足していく。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"


def _template(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _css():
    return APP_CSS.read_text(encoding="utf-8")


def test_show_dialog_creates_native_dialog():
    base = _template("base.html")
    start = base.find("function showDialog")
    assert start != -1
    region = base[start:base.find("async function withBusy", start)]
    assert "createElement('dialog')" in region or \
        'createElement("dialog")' in region, \
        "showDialog がネイティブ <dialog> 要素を生成していません"
    assert "showModal()" in region, \
        "showDialog が showModal() で開いていません"
    assert "closedby" in region, \
        "showDialog に背面クリックで閉じる closedby がありません"
    assert "aria-labelledby" in region, \
        "showDialog の名前付けが aria-labelledby になっていません"
    # ネイティブ要素では role / aria-modal の手付けは不要で、
    # レビューチェックリスト（モダンWeb）でも付けない決まり。
    assert "role', 'dialog'" not in region
    assert "aria-modal" not in region


def test_form_dialog_shell_supports_native_dialog():
    base = _template("base.html")
    assert "showModal()" in base
    # 殻は <dialog> 要素を受け取り、Esc（cancel）と背面クリックを
    # 取消として扱う（動的編集の Promise を null で確定させる）。
    assert "addEventListener('cancel'" in base or \
        'addEventListener("cancel"' in base, \
        "殻がネイティブ dialog の cancel（Esc）を扱っていません"
    assert "_formDialogCancel" in base


def test_css_dialog_backdrop_and_entry_animation():
    css = _css()
    assert "dialog.dlg::backdrop" in css, \
        "::backdrop の型（背面色）がありません"
    assert "var(--color-overlay)" in css.split("dialog.dlg::backdrop")[1][:300]
    assert "dialog.dlg:not([open])" in css, (
        "閉じた dialog を隠す型がありません"
        "（.dlg の display:flex が UA の非表示に勝つため）"
    )
    assert "@starting-style" in css, \
        "表示開始時のアニメーション（@starting-style）がありません"
    assert "allow-discrete" in css, \
        "トップレイヤーの遷移（overlay / display の allow-discrete）がありません"
    # 既存の見た目（角丸・影・最大幅・余白）は .dlg の型のまま。
    dlg_rule = re.search(r"\.dlg \{([^}]*)\}", css).group(1)
    assert "max-width: 420px" in dlg_rule
    assert "border-radius: var(--radius-dialog)" in dlg_rule
    assert "padding: 20px 20px" in dlg_rule


def test_css_reduced_motion_keeps_opacity_transition():
    css = _css()
    start = css.find("@media (prefers-reduced-motion: reduce)")
    assert start != -1
    region = css[start:start + 600]
    # 空間的な動き（変形）は止め、不透明度の遷移は止めない
    # （DESIGN.md 第8節）。
    assert "dialog.dlg" in region
    assert "opacity" in region


# 画面ごとの移行済み一覧（画面ごとの PR で足していく）。
MIGRATED_SCREENS = {
    "dashboard.html": ["holding-add-dialog", "holding-import-dialog"],
    "orders.html": [
        "buy-add-dialog", "sell-add-dialog", "exec-add-dialog",
        "correct-dialog", "baseline-choice-dialog",
        "stock-event-add-dialog", "stock-event-delete-dialog",
    ],
    "settings.html": [
        "ai-conn-dialog", "ai-skill-dialog", "ai-req-dialog",
    ],
    "_benefit_editor.html": [],
    "candidates.html": [],
    "benefit_memos.html": [],
    "component_catalog.html": ["catalog-form-dialog", "catalog-tall-dialog"],
}


def test_migrated_screens_use_native_dialog():
    for template, ids in MIGRATED_SCREENS.items():
        text = _template(template)
        for dialog_id in ids:
            assert re.search(
                rf'<dialog class="dlg[^"]*" id="{dialog_id}"', text), (
                f"{template} の {dialog_id} がネイティブ <dialog> "
                "になっていません"
            )
        assert "dlg-overlay" not in text, (
            f"{template} に手作り overlay が残っています"
        )
        assert 'role="dialog"' not in text, (
            f"{template} に role=dialog の手付けが残っています"
        )


def test_migrated_dynamic_editors_create_native_dialog():
    for template in ("settings.html", "_benefit_editor.html", "candidates.html", "benefit_memos.html"):
        text = _template(template)
        assert "createElement('dialog')" in text, (
            f"{template} の動的ダイアログがネイティブ <dialog> "
            "になっていません"
        )


def test_no_legacy_overlay_remains():
    # 全画面移行後は手作り overlay の殻・CSS を残さない。
    assert "dlg-overlay" not in _template("base.html")
    assert "dlg-overlay" not in _css()
    for template in MIGRATED_SCREENS:
        assert "dlg-overlay" not in _template(template), template
