"""表内の省略テキスト用ツールチップの Popover API 移行（#708）の仕様テスト。

仕様（合意済み）:
- 「？」用に用意した共有 popover 要素（#tooltip-popover）を表内の
  省略テキスト（.memo-tip）でも使い、ホバー／フォーカスで全文を
  表示し、離れたら／blur／Esc で閉じる。省略テキスト自体も
  キーボードでフォーカスできる（tabindex、aria-describedby）。
- 見た目は現行どおり（navy 吹き出し、300px 幅、padding 10px 12px、
  13px/1.6、pre-wrap）。配置はトリガーの下6px・左端揃えで、
  画面端でははみ出さないよう調整し、下に入らなければ上へ。
  トップレイヤーで表のスクロール領域からはみ出させない。
- 未対応ブラウザ（showPopover が無い）では title 属性表示へ落とし、
  全文を失わない。空の箱が見えない（共有要素の既定非表示は #707）。
- AIスクリーニング画面で動的に生成される .memo-tip も同じ形
  （tabindex、aria-describedby）に揃える。
- 手作り div（.memo-tip-box）の生成・位置計算コードと CSS を削除する。
- 「？」側の挙動（270px、右端／左端揃え）は壊さない。

実ブラウザでの開閉・配置は tests_e2e/test_memo_tip_popover_708.py で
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


def _tooltip_script():
    """base.html の共有スクリプトからツールチップ部を切り出す。"""
    base = _base()
    start = base.find("Tooltips:")
    assert start != -1, "base.html にツールチップの配線がありません"
    # 次の関心事（ラベル付きチェックボックス）の手前まで。
    end = base.find("Labeled checkbox", start)
    assert end != -1
    return base[start:end]


# --------------------------------------------------- 省略テキストの形


def test_memo_tip_is_focusable_and_points_to_shared_popover(client, db):
    seed_settings(db)
    page = client.get("/component-catalog").text
    m = re.search(
        r'<span class="memo-tip" tabindex="0" data-tip="([^"]+)" '
        r'aria-describedby="tooltip-popover">([^<]+)</span>',
        page,
    )
    assert m, (
        "memo_tip がフォーカス可能で共有 popover を指す形に"
        "なっていません"
    )
    full, shown = m.groups()
    assert len(full) > 20, full
    assert shown == full[:20] + "…", (full, shown)


def test_ai_screening_dynamic_memo_tip_same_shape():
    # 動的生成（理由セル）もマクロと同じ形: tabindex と
    # aria-describedby を付け、全文は data-tip に入れる。理由は
    # 重いテキストなので600px用のクラスも付く（#754）。
    src = (TEMPLATES / "ai_screening.html").read_text(encoding="utf-8")
    assert "span.className = 'memo-tip memo-tip-wide'" in src
    assert "span.tabIndex = 0" in src, (
        "動的生成の .memo-tip がフォーカス可能になっていません"
    )
    assert "span.setAttribute('aria-describedby', 'tooltip-popover')" in src, (
        "動的生成の .memo-tip が共有 popover を指していません"
    )
    assert "span.dataset.tip = breakSentences(reason)" in src


# ------------------------------------------------------- 見た目（CSS）


def test_memo_popover_style_matches_current_look():
    css = _css()
    m = re.search(r"#tooltip-popover\.tip-memo \{([^}]*)\}", css)
    assert m, "表内用（300px）の吹き出しスタイルがありません"
    body = m.group(1)
    # 現行 .memo-tip-box との差分（幅と折り返し）だけを上書きし、
    # 色・余白・文字・影は共有 popover の基本形（#707）を引き継ぐ。
    assert "width: 300px" in body
    assert "white-space: pre-wrap" in body


def test_handmade_memo_tip_box_removed():
    # 手作り div の生成コードと CSS は残さない。
    assert "memo-tip-box" not in _base(), (
        "base.html に手作り div（.memo-tip-box）の生成が残っています"
    )
    assert ".memo-tip-box" not in _css(), (
        "app.css に .memo-tip-box のルールが残っています"
    )
    # 省略テキスト自体の点線下線は現行どおり残す。
    assert re.search(r"\.memo-tip \{[^}]*border-bottom: 1px dotted", _css())


# ---------------------------------------------------------- 配線（JS）


def test_wiring_covers_memo_tip_with_shared_popover():
    script = _tooltip_script()
    # .help と .memo-tip を同じ委譲・同じ共有 popover で扱う
    # （部分更新・動的生成の要素でも再配線なしで動く）。
    assert "closest('.help, .memo-tip')" in script, (
        "ツールチップの委譲が .memo-tip を対象にしていません"
    )
    assert "showPopover" in script
    assert "hidePopover" in script
    for event in ("mouseover", "mouseout", "focusin", "focusout"):
        assert re.search(
            r"document\.addEventListener\('" + event + r"'", script
        ), f"{event} が document への委譲になっていません"
    # Esc で閉じる（DESIGN.md 第10節）。
    assert "'Escape'" in script
    # 全文は data-tip から共有 popover へ入れる。
    assert "dataset.tip" in script


def test_fallback_to_title_covers_memo_tip():
    script = _tooltip_script()
    # showPopover の有無で判定し、無ければ title 属性へ落とす。
    # 対象は .help と .memo-tip の両方（同じ target 判定を通る）。
    assert re.search(r"typeof .*showPopover", script), (
        "showPopover の対応判定がありません"
    )
    assert re.search(r"\.title\s*=", script), (
        "未対応時に title 属性へ落とす処理がありません"
    )
