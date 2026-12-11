"""AIスキル／要望テンプレート編集ダイアログの横幅を接続ダイアログに揃える。

仕様（2026-12-11 ろじさん依頼、確定済み）:
- AIスキル編集ダイアログと要望テンプレート編集ダイアログの横幅を、
  AIモデル接続編集ダイアログと同じ幅（#425 で 420px → 640px に
  拡大済み）に揃える。どちらもテキストエリアを持つため広い方がよい。
- 接続ダイアログ専用指定の幅を共通化するか、個別指定を揃えるかは
  DESIGN.md の型に照らして実装担当が判断し理由を残す。本テストは
  実装方式（共通クラス／個別のインライン style／CSS 変数など）を
  縛らず、「両ダイアログが接続ダイアログと同じ幅指定になる」こと
  だけを定義する。

現行の幅指定（main e4adae0 時点）:
- 共通 .dlg（web/app/static/app.css）: max-width: 420px、
  width: calc(100% - 40px)。
- モデル接続（#ai-conn-overlay 内）: インライン
  style="width:min(640px, 92vw); max-width:640px" → 実効 640px。
- スキル（#ai-skill-overlay 内）: インライン
  style="width:min(860px, 92vw)" のみ。max-width の上書きが無いため
  共通 .dlg の 420px に頭打ちされ、実効は 420px。
- 要望テンプレート（#ai-req-overlay 内）: 幅指定なし → 実効 420px。

本テストで固定する契約:
- 判定は「実効の上限幅」で行う。width と max-width の両方を見て、
  小さい方を実効幅とする（width だけ広げても max-width に
  頭打ちされる現行スキルの形を合格にしないため。#425 の
  test_dialog_is_wider_than_default は width 側の最大値だけを
  見ていた）。
- 幅指定の出所は問わない：インライン style、ダイアログ本体の
  追加クラスに対する app.css の規則、CSS 変数経由のいずれでも、
  実効幅が接続ダイアログと一致し 640px であれば合格とする。
- 対象外のダイアログ（注文・保有株追加）まで広げないこと。
  共通 .dlg 自体を 640px に変える形は、対象外も狭いままに
  保たれる場合にだけ合格とする。

Red の確認（想定）: スキル・要望テンプレートの実効幅は現行
420px で接続ダイアログの 640px と一致しないため、両ダイアログの
テストは失敗する。接続ダイアログが 640px のままであることと、
対象外ダイアログが 420px のままであることは回帰防止として
実装前から合格する想定。
"""

import re
from pathlib import Path

import pytest

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
CSS_PATH = REPO_ROOT / "web" / "app" / "static" / "app.css"
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"

CONNECTION_WIDTH = 640
DEFAULT_WIDTH = 420

# (overlay id, 利用者向けの呼び名)
CONNECTION = ("ai-conn-overlay", "AIモデル接続編集ダイアログ")
SKILL = ("ai-skill-overlay", "AIスキル編集ダイアログ")
REQUEST_TEMPLATE = ("ai-req-overlay", "要望テンプレート編集ダイアログ")


# ---------------------------------------------------------------- helpers

def _parse_declarations(body):
    """CSS 宣言ブロック／style 属性を {プロパティ: (値, !important)} に。"""
    decls = {}
    for part in body.split(";"):
        if ":" not in part:
            continue
        prop, value = part.split(":", 1)
        prop = prop.strip().lower()
        value = value.strip()
        important = value.lower().endswith("!important")
        if important:
            value = value[: -len("!important")].strip()
        # 論理プロパティも幅指定として同じ扱いにする。
        prop = {"inline-size": "width",
                "max-inline-size": "max-width"}.get(prop, prop)
        if prop:
            decls[prop] = (value, important)
    return decls


def _css_rules():
    """app.css の規則を [(セレクタ, 宣言, 出現順)] で返す。"""
    css = re.sub(r"/\*.*?\*/", "", CSS_PATH.read_text(encoding="utf-8"),
                 flags=re.S)
    rules = []
    for order, m in enumerate(re.finditer(r"([^{}]+)\{([^{}]*)\}", css)):
        decls = _parse_declarations(m.group(2))
        for selector in m.group(1).split(","):
            selector = selector.strip()
            if selector and not selector.startswith("@"):
                rules.append((selector, decls, order))
    return rules


def _compound_matches(compound, classes, element_id, attrs):
    """セレクタの1要素分（例: .dlg.dlg-wide）が要素に当たるか。"""
    for cls in re.findall(r"\.([\w-]+)", compound):
        if cls not in classes:
            return False
    for id_ in re.findall(r"#([\w-]+)", compound):
        if id_ != element_id:
            return False
    for name, value in re.findall(
            r"\[\s*([\w-]+)\s*(?:=\s*[\"']?([^\"'\]]*)[\"']?)?\]", compound):
        if name not in attrs:
            return False
        if value and attrs[name] != value:
            return False
    tag = re.match(r"^([a-zA-Z][\w-]*)", compound)
    if tag and tag.group(1).lower() != "div":
        return False
    # :hover 等の状態疑似クラス付きは通常時の幅指定ではない。
    if ":" in compound:
        return False
    return bool(re.findall(r"[.#\[]", compound)) or compound == "*"


def _selector_matches(selector, classes, element_id, attrs,
                      ancestor_ids, ancestor_classes):
    compounds = [c for c in re.split(r"\s*[>+~]\s*|\s+", selector) if c]
    if not compounds:
        return False
    if not _compound_matches(compounds[-1], classes, element_id, attrs):
        return False
    for compound in compounds[:-1]:
        if not _compound_matches(compound, ancestor_classes, None, {}):
            ids = re.findall(r"#([\w-]+)", compound)
            if not (ids and all(i in ancestor_ids for i in ids)
                    and not re.findall(r"\.([\w-]+)", compound)):
                return False
    return True


def _specificity(selector):
    return (len(re.findall(r"#[\w-]+", selector)),
            len(re.findall(r"\.[\w-]+|\[[^\]]*\]", selector)),
            len(re.findall(r"(?:^|[\s>+~])[a-zA-Z][\w-]*", selector)))


def _resolve_vars(value, variables):
    for _ in range(5):
        m = re.search(r"var\(\s*(--[\w-]+)\s*(?:,([^)]*))?\)", value)
        if not m:
            return value
        replacement = variables.get(m.group(1), (m.group(2) or "").strip())
        value = value[: m.start()] + replacement + value[m.end():]
    return value


def _cap_px(value):
    """幅指定の値から上限（px）を取り出す。画面幅依存だけなら無限大。"""
    value = value.strip().lower()
    if value in ("", "none", "auto", "unset", "initial", "inherit"):
        return float("inf")
    if value.startswith("clamp("):
        # clamp(最小, 推奨, 最大) の上限は最大値。
        value = value.rsplit(",", 1)[-1]
    elif value.startswith("min("):
        pass  # min(640px, 92vw) の上限は px 側
    elif "%" in value or "vw" in value or "vh" in value:
        return float("inf")  # calc(100% - 40px) 等は画面幅が上限
    px = [float(n) for n in re.findall(r"([\d.]+)px", value)]
    px += [float(n) * 16 for n in re.findall(r"([\d.]+)r?em", value)]
    return min(px) if px else float("inf")


def _effective_width(tag, ancestor_ids=(), ancestor_classes=()):
    """ダイアログ本体タグの実効上限幅（px）を CSS と合わせて求める。"""
    attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
    classes = set(attrs.get("class", "").split())
    element_id = attrs.get("id")
    matched = [
        (selector, decls, order)
        for selector, decls, order in _css_rules()
        if selector == ":root"
        or _selector_matches(selector, classes, element_id, attrs,
                             set(ancestor_ids), set(ancestor_classes))
    ]
    matched.sort(key=lambda r: (_specificity(r[0]), r[2]))

    variables = {}
    normal, important = {}, {}
    for _selector, decls, _order in matched:
        for prop, (value, is_important) in decls.items():
            if prop.startswith("--"):
                variables[prop] = value
            elif is_important:
                important[prop] = value
            else:
                normal[prop] = value
    for prop, (value, is_important) in _parse_declarations(
            attrs.get("style", "")).items():
        if prop.startswith("--"):
            variables[prop] = value
        elif is_important:
            important[prop] = value
        else:
            normal[prop] = value
    # !important はインライン style より優先される。
    normal.update(important)

    caps = [_cap_px(_resolve_vars(normal[prop], variables))
            for prop in ("width", "max-width") if prop in normal]
    assert caps and min(caps) != float("inf"), (
        f"ダイアログの幅指定から上限幅を読み取れません: {tag} / {normal}")
    return min(caps)


def _dialog_tag(page_html, overlay_id, label):
    start = page_html.find(f'id="{overlay_id}"')
    assert start >= 0, f"{label}（#{overlay_id}）が設定画面にありません"
    m = re.search(r'<div class="dlg(?=[\s"])[^>]*>', page_html[start:])
    assert m, f"{label}のダイアログ本体（.dlg）がありません"
    return m.group(0)


def _settings_page(client, db):
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    return r.text


def _width_of(page_html, dialog):
    overlay_id, _label = dialog
    # overlay は開くと .show が付く（openFormDialog）前提で見る。
    return _effective_width(
        _dialog_tag(page_html, overlay_id, dialog[1]),
        ancestor_ids={overlay_id},
        ancestor_classes={"dlg-overlay", "show"},
    )


# ---------------------------------------------------------------- tests

def test_connection_dialog_width_stays_640(client, db):
    """回帰防止：基準になる接続ダイアログは #425 の 640px のまま。"""
    page = _settings_page(client, db)
    width = _width_of(page, CONNECTION)
    assert width == CONNECTION_WIDTH, (
        f"{CONNECTION[1]}の実効幅が {CONNECTION_WIDTH}px ではなく "
        f"{width:g}px です")


@pytest.mark.parametrize("dialog", [SKILL, REQUEST_TEMPLATE],
                         ids=["skill", "request-template"])
def test_textarea_dialog_same_width_as_connection(client, db, dialog):
    page = _settings_page(client, db)
    connection = _width_of(page, CONNECTION)
    width = _width_of(page, dialog)
    assert width == connection == CONNECTION_WIDTH, (
        f"{dialog[1]}の実効幅が {width:g}px で、"
        f"{CONNECTION[1]}の {connection:g}px"
        f"（{CONNECTION_WIDTH}px）に揃っていません")


@pytest.mark.parametrize("template", ["orders.html", "dashboard.html"])
def test_other_dialogs_keep_default_width(template):
    """回帰防止：対象外のダイアログまで広げない（現行 420px）。"""
    html = (TEMPLATES / template).read_text(encoding="utf-8")
    m = re.search(r'<div class="dlg(?=[\s"])[^>]*>', html)
    assert m, f"{template} にダイアログ本体（.dlg）がありません"
    width = _effective_width(m.group(0),
                             ancestor_classes={"dlg-overlay", "show"})
    assert width == DEFAULT_WIDTH, (
        f"{template} の対象外ダイアログの実効幅が "
        f"{DEFAULT_WIDTH}px ではなく {width:g}px です")
