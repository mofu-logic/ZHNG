"""トースト部品の期待する振る舞い（赤テスト）。

仕様の正本は DESIGN.md 第6節「部品目録」のトースト定義:

- 操作の成功など、読み返しが要らない軽い結果を伝える
  ポップアップ。画面に重ねて短時間表示し、フェードアウトして
  自動で消える。表示中も操作を妨げない。理由を読んで対処が
  要る伝達（失敗など）には使わない。

実装の形（このテストで固定する）:

- base.html の共通スクリプトに showToast(message) を定義する
  （showDialog や withBusy と同じ共通スクリプトの置き方）。
  任意の画面から呼べる。
- トーストの要素はクラス toast を持ち、テキストとして
  message を表示する。
- 表示は約2〜3秒で、その後フェードアウト（opacity の
  トランジション）して DOM から取り除かれる。
- トーストは pointer-events: none で、表示中も下の要素の
  操作を妨げない。
- スタイルは web/app/static/app.css に .toast として定義し、
  色は既存トークン（navy 背景・surface 文字）を使う。
- 部品見本ページ（/component-catalog）に「トースト」の節を
  追加し、用途とパラメータの注記（既存の spec マクロの形式）と、
  押すと showToast を呼ぶ見本ボタンを置く。ボタンの id は
  catalog-show-toast とする。

流儀は tests/test_busy_indicator_267.py（テンプレート実物の
静的照合、アンカーで範囲を切り分ける）と
tests/test_component_catalog_page.py（client/db フィクスチャで
描画結果を固定する）に合わせる。JS の構造は深く固定しない。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
STATIC_DIR = REPO_ROOT / "web" / "app" / "static"

PAGE_PATH = "/component-catalog"


def _template(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _css():
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def _toast_region():
    """base.html の共通スクリプトから showToast の定義範囲を切り出す。"""
    base = _template("base.html")
    m = re.search(r"function\s+showToast\s*\(", base)
    assert m, (
        "base.html の共通スクリプトに showToast の定義が"
        "ありません（トーストの骨格が集約されていません）"
    )
    start = m.start()
    # 次の共通関数の定義、またはスクリプト末尾までを範囲とする。
    ends = [
        pos
        for marker in (
            "\n  function showDialog",
            "\n  async function withBusy",
            "\n  async function runDeleteFlow",
            "\n  function openFormDialog",
        )
        if (pos := base.find(marker, start + 1)) != -1
    ]
    end = min(ends) if ends else start + 4000
    return base[start:end]


def _toast_css_block():
    css = _css()
    m = re.search(r"\.toast\s*\{([^}]*)\}", css)
    assert m, "app.css に .toast の定義がありません"
    return m.group(1)


# ------------------------------------------------- 共通スクリプト


def test_base_defines_show_toast():
    region = _toast_region()
    header = region[:200]
    assert "message" in header, (
        "showToast の引数に message がありません"
        "（showToast(message) の形であること）"
    )


def test_rendered_page_includes_show_toast(client, db):
    page = client.get(PAGE_PATH).text
    assert "showToast" in page, (
        "描画された画面に showToast の定義が含まれていません"
        "（base.html の共通スクリプトに置かれていません）"
    )


def test_show_toast_creates_toast_element_with_message():
    region = _toast_region()
    assert "createElement" in region, (
        "showToast がトーストの要素を生成していません"
    )
    assert re.search(
        r"(?:className\s*=\s*['\"]toast['\"]"
        r"|classList\.add\(\s*['\"]toast['\"])",
        region,
    ), "showToast が生成する要素にクラス toast が付いていません"
    assert re.search(r"textContent\s*=\s*message", region), (
        "showToast が message を要素のテキストとして表示していません"
    )
    assert re.search(
        r"document\.body\.(?:appendChild|append)\s*\(", region
    ), "showToast が生成した要素を document.body に追加していません"


def test_show_toast_removes_element_after_timeout():
    region = _toast_region()
    assert "setTimeout" in region, (
        "showToast に時間経過で消すための setTimeout がありません"
        "（表示は約2〜3秒で自動で消えること）"
    )
    assert re.search(r"\.remove\s*\(\s*\)|removeChild\s*\(", region), (
        "showToast が時間経過後にトースト要素を DOM から"
        "取り除いていません"
    )


# ------------------------------------------------- スタイル


def test_css_defines_toast():
    # 定義があること自体は _toast_css_block の assert で固定する。
    block = _toast_css_block()
    assert block.strip(), ".toast の定義が空です"


def test_css_toast_fades_out_and_does_not_block():
    block = _toast_css_block()
    assert re.search(r"transition\s*:[^;]*opacity", block), (
        ".toast に opacity のトランジションがありません"
        "（フェードアウトして消えること）"
    )
    assert re.search(r"pointer-events\s*:\s*none", block), (
        ".toast に pointer-events: none がありません"
        "（表示中も下の要素の操作を妨げないこと）"
    )


def test_css_toast_uses_existing_tokens():
    block = _toast_css_block()
    assert re.search(
        r"background(?:-color)?\s*:[^;]*var\(--color-navy\)", block
    ), ".toast の背景が既存トークン（--color-navy）を使っていません"
    assert re.search(r"color\s*:[^;]*var\(--color-surface\)", block), (
        ".toast の文字色が既存トークン（--color-surface）を"
        "使っていません"
    )


# ------------------------------------------------- 部品見本ページ


def test_catalog_page_has_toast_section(client, db):
    r = client.get(PAGE_PATH)
    assert r.status_code == 200, (PAGE_PATH, r.status_code)
    page = r.text
    assert "トースト" in page, (
        "部品見本ページに「トースト」の節がありません"
    )
    assert 'id="catalog-show-toast"' in page, (
        "部品見本ページに id=\"catalog-show-toast\" の見本ボタンが"
        "ありません"
    )


def test_catalog_template_wires_toast_button_to_show_toast():
    template = _template("component_catalog.html")
    assert 'id="catalog-show-toast"' in template, (
        "component_catalog.html に見本ボタン "
        "id=\"catalog-show-toast\" がありません"
    )
    # ボタンのクリックが showToast の呼び出しに繋がっていること。
    # 見本ページ側の配線（addEventListener 等）でも、ボタンの
    # onclick 属性でもよいが、showToast(...) の呼び出しが
    # 見本ページ内にあることを固定する。
    assert re.search(r"showToast\s*\(", template), (
        "component_catalog.html に showToast の呼び出しがありません"
        "（見本ボタンを押すと showToast を呼ぶ形であること）"
    )
    # 用途とパラメータの注記は既存の spec マクロの形式で置く。
    toast_at = template.find("トースト")
    assert toast_at != -1, "component_catalog.html に「トースト」がありません"
    window = template[max(0, toast_at - 2000):toast_at + 4000]
    assert "用途：" in window and "パラメータ：" in window, (
        "「トースト」の節に spec マクロ形式の用途とパラメータの"
        "注記がありません"
    )
