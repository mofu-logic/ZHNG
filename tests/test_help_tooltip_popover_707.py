"""「？」ツールチップの Popover API 移行（#707）の仕様テスト。

仕様（合意済み）:
- 共有の popover 要素を base.html に1つ置き（popover="manual"、
  role="tooltip"）、help_tip のホバー／フォーカスで表示し、
  離れたら／blur／Esc で閉じる。イベントは document への委譲で、
  部分更新で差し替わった要素でも動く。
- 見た目は現行どおり（navy 吹き出し、270px 幅、padding 10px 12px、
  13px/1.6、pre-line）。配置はトリガーの下8px、通常は右端揃え、
  tip_right は左端揃え。画面端ではみ出さないよう最小限の調整。
- 未対応ブラウザ（showPopover が無い）では title 属性表示へ落とし、
  説明文を失わない。未対応時に共有 popover 要素が空の箱として
  見えない（既定で非表示）。
- help_tip は aria-describedby で共有 popover を指す。
- 表内の memo_tip は #708 の範囲で、今回は触らない。

実ブラウザでの開閉は tests_e2e/test_help_tooltip_popover_707.py で
固定し、ここでは描画結果と配線（静的な形）を固定する。
"""
import re
from pathlib import Path

from conftest import seed_settings

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"
APP_CSS = ROOT / "web" / "app" / "static" / "app.css"


def _base():
    return (TEMPLATES / "base.html").read_text(encoding="utf-8")


def _css():
    return APP_CSS.read_text(encoding="utf-8")


def _help_script():
    """base.html の共有スクリプトから「？」ツールチップ部を切り出す。"""
    base = _base()
    start = base.find("Help tooltip")
    assert start != -1, "base.html に「？」ツールチップの配線がありません"
    # 次の関心事（ラベル付きチェックボックス）の手前まで。
    end = base.find("Labeled checkbox", start)
    assert end != -1
    return base[start:end]


# ------------------------------------------------- 共有 popover 要素


def test_shared_popover_element_rendered_once(client, db):
    seed_settings(db)
    page = client.get("/component-catalog").text
    found = re.findall(
        r'<div id="tooltip-popover" popover="manual" role="tooltip">'
        r"</div>",
        page,
    )
    assert len(found) == 1, (
        f"共有 popover 要素は1つのはずが {len(found)} 件です"
    )


def test_help_tip_points_to_shared_popover(client, db):
    seed_settings(db)
    page = client.get("/component-catalog").text
    assert re.search(
        r'<span class="help" tabindex="0" data-tip="[^"]+" '
        r'aria-describedby="tooltip-popover">\?</span>',
        page,
    ), "help_tip が aria-describedby で共有 popover を指していません"


# ------------------------------------------------------- 見た目（CSS）


def test_help_pseudo_element_tooltip_removed():
    css = _css()
    assert ".help::after" not in css, (
        "CSS 疑似要素の吹き出し（.help::after）が残っています"
    )
    assert ".help.tip-right::after" not in css


def test_popover_style_matches_current_look():
    css = _css()
    m = re.search(r"#tooltip-popover \{([^}]*)\}", css)
    assert m, "#tooltip-popover のスタイルがありません"
    body = m.group(1)
    for decl in (
        "width: 270px",
        "white-space: pre-line",
        "background: var(--color-navy)",
        "color: var(--color-surface)",
        "font-size: 13px",
        "line-height: 1.6",
        "padding: 10px 12px",
        "border-radius: var(--radius-md)",
        "box-shadow: 0 4px 16px rgba(0,0,0,.25)",
        "pointer-events: none",
        # 未対応ブラウザで空の箱として見えないよう既定は非表示。
        "display: none",
        # popover の UA スタイル（中央配置・枠・余白）を打ち消す。
        "margin: 0",
        "border: 0",
    ):
        assert decl in body, f"#tooltip-popover に {decl} がありません"
    assert re.search(
        r"#tooltip-popover:popover-open \{[^}]*display: block", css
    ), ":popover-open で表示する規則がありません"


# ---------------------------------------------------------- 配線（JS）


def test_wiring_uses_popover_api_with_delegation():
    script = _help_script()
    assert "showPopover" in script
    assert "hidePopover" in script
    # 部分更新で差し替わった要素でも動くよう document へ委譲する。
    for event in ("mouseover", "mouseout", "focusin", "focusout"):
        assert re.search(
            r"document\.addEventListener\('" + event + r"'", script
        ), f"{event} が document への委譲になっていません"
    # Esc で閉じる（DESIGN.md 第10節）。
    assert "'Escape'" in script
    # 説明文は data-tip から共有 popover へ入れる。
    assert "dataset.tip" in script


def test_fallback_to_title_when_popover_unsupported():
    script = _help_script()
    # showPopover の有無で判定し、無ければ title 属性へ落とす。
    assert re.search(r"typeof .*showPopover", script), (
        "showPopover の対応判定がありません"
    )
    assert re.search(r"\.title\s*=", script), (
        "未対応時に title 属性へ落とす処理がありません"
    )


def test_memo_tip_wiring_untouched():
    # 表内 memo_tip（#708 の範囲）は現行の手作り div のまま残す。
    base = _base()
    assert "memo-tip-box" in base
    assert ".memo-tip-box" in _css()
