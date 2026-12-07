"""Issue #288 PR-2: 共通CSSの型寄せ（項目1〜3）.

仕様（期待する振る舞い）:

1. フィルタ欄の入力・選択（.filters input, .filters select）は
   入力欄の型（DESIGN.md 第3節: 入力は 14px）に寄せる。
   現在は表・ボタン等の 14.5px になっており、14px にする。
   角丸は維持する（var(--radius-md) = 8px）。
2. スイッチのつまみ（.switch::after）に影を付けない。
   DESIGN.md 第5節で影は浮き要素だけ（ダイアログと
   ツールチップのみ）と定められており、スイッチは浮き要素
   ではない。box-shadow はダイアログ／ツールチップの
   ルールと、浮き要素であるトースト（控えめな影を認める
   決定に変更）にだけ残る。
3. 共通入力欄のセレクタに input[type="time"] を含める。
   設定画面の開始時刻欄（settings.html の
   <input type="time" name="fetch_start_time">）が、text／
   number／date と同じ入力欄の型（14px・padding・枠線・
   角丸 var(--radius-sm)）に乗るようにする。

流儀は tests/test_typography_262.py と
tests/test_tag_attention_267.py（app.css を直接読む静的照合）
に合わせる。DB・実時刻・実ネットワークには依存しない。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"
SETTINGS_TEMPLATE = (
    REPO_ROOT / "web" / "app" / "templates" / "settings.html"
)

CSS = APP_CSS.read_text(encoding="utf-8")


def _rules():
    pairs = []
    for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", CSS):
        sel = " ".join(selector.split()).replace('"', "")
        pairs.append((sel, body))
    return pairs


def _decls(selector):
    for sel, body in _rules():
        if sel == selector:
            out = {}
            for part in body.split(";"):
                if ":" in part:
                    k, v = part.split(":", 1)
                    out[k.strip()] = v.strip()
            return out
    raise AssertionError(f"app.css has no rule for {selector!r}")


def _root_vars():
    m = re.search(r":root\s*\{([^}]*)\}", CSS)
    assert m, "app.css must define the design tokens in a :root block"
    return {
        name: value.strip()
        for name, value in re.findall(
            r"(--[\w-]+)\s*:\s*([^;]+);", m.group(1)
        )
    }


def _common_input_selector():
    # The shared input rule is the one whose selector list carries
    # input[type=text]; return its full selector list.
    for sel, _body in _rules():
        if "input[type=text]" in sel:
            return sel
    raise AssertionError(
        "app.css has no shared input rule for input[type=text]"
    )


# --- 項目1: .filters の入力・選択は 14px（角丸 8px は維持） ---

def test_filters_inputs_use_input_font_size():
    decls = _decls(".filters input, .filters select")
    assert decls["font-size"] == "14px", (
        ".filters input, .filters select の font-size は入力欄の型 "
        f"14px でなければなりません (got {decls.get('font-size')!r})"
    )


def test_filters_inputs_keep_medium_radius():
    decls = _decls(".filters input, .filters select")
    assert decls["border-radius"] == "var(--radius-md)", (
        ".filters の角丸は var(--radius-md) のまま維持しなければ"
        f"なりません (got {decls.get('border-radius')!r})"
    )
    assert _root_vars()["--radius-md"] == "8px", (
        "--radius-md は 8px のままでなければなりません "
        f"(got {_root_vars().get('--radius-md')!r})"
    )


# --- 項目2: .switch::after に影は無い（影は浮き要素のみ） ---

def test_switch_knob_has_no_box_shadow():
    decls = _decls(".switch::after")
    assert "box-shadow" not in decls, (
        ".switch::after に box-shadow が残っています。"
        "影はダイアログとツールチップのみです "
        f"(got {decls.get('box-shadow')!r})"
    )


def test_box_shadow_only_on_dialog_and_tooltips():
    allowed = {".dlg", ".memo-tip-box", ".help::after", ".toast"}
    offenders = [
        sel
        for sel, body in _rules()
        if "box-shadow" in body and sel not in allowed
    ]
    assert offenders == [], (
        "box-shadow はダイアログ（.dlg）とツールチップ"
        "（.memo-tip-box／.help::after）とトースト（.toast）"
        "だけに付けられます。"
        f"対象外のルール: {offenders}"
    )


# --- 項目3: 共通入力欄に input[type="time"] が含まれる ---

def test_common_input_rule_includes_time_input():
    sel = _common_input_selector()
    parts = [part.strip() for part in sel.split(",")]
    assert "input[type=time]" in parts, (
        "共通入力欄のセレクタに input[type=time] が含まれていません。"
        "設定画面の開始時刻欄が入力欄の型に乗りません "
        f"(selector: {sel!r})"
    )


def test_common_input_rule_keeps_existing_types():
    sel = _common_input_selector()
    parts = [part.strip() for part in sel.split(",")]
    for existing in ("input[type=text]", "input[type=number]",
                     "input[type=date]"):
        assert existing in parts, (
            f"共通入力欄のセレクタから {existing} が外れています"
        )
    # The settings page really does render a time input that
    # this shared rule is meant to cover.
    settings = SETTINGS_TEMPLATE.read_text(encoding="utf-8")
    assert 'type="time"' in settings and "fetch_start_time" in settings, (
        "settings.html に開始時刻の time 入力欄がありません"
    )
