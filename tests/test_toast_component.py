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
- 表示は約1秒（フェード開始まで 1000ms）で、その後
  フェードアウト（opacity のトランジション）して DOM から
  取り除かれる。
- トーストは pointer-events: none で、表示中も下の要素の
  操作を妨げない。
- スタイルは web/app/static/app.css に .toast として定義し、
  背景 #595959・文字 #ffffff・枠線 1px solid #4d4d4d・
  影 0 4px 16px rgba(20,28,45,0.24) とする（合意済み新仕様）。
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


def test_css_toast_uses_new_colors():
    block = _toast_css_block()
    assert re.search(r"background(?:-color)?\s*:\s*#595959\b", block, re.I), (
        ".toast の背景が #595959 ではありません"
    )
    assert re.search(r"(?<!-)color\s*:\s*#ffffff\b", block, re.I), (
        ".toast の文字色が #ffffff ではありません"
    )


def test_css_toast_has_new_border_and_shadow():
    block = _toast_css_block()
    assert re.search(
        r"border\s*:\s*1px\s+solid\s+#4d4d4d\b", block, re.I
    ), ".toast の枠線が 1px solid #4d4d4d ではありません"
    normalized = re.sub(r"\s+", " ", block)
    normalized = normalized.replace("rgba(20, 28, 45, 0.24)", "rgba(20,28,45,0.24)")
    assert "box-shadow" in normalized and re.search(
        r"box-shadow\s*:\s*0 4px 16px rgba\(20,28,45,0\.24\)", normalized
    ), ".toast の影が 0 4px 16px rgba(20,28,45,0.24) ではありません"


def test_show_toast_starts_fade_after_about_one_second():
    region = _toast_region()
    delays = [int(x) for x in re.findall(r",\s*(\d+)\s*\)", region)]
    assert 1000 in delays, (
        f"showToast のフェード開始までの時間が 1000ms ではありません: {delays}"
    )
    assert 2600 not in delays, (
        f"showToast に旧仕様の 2600ms が残っています: {delays}"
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


def test_catalog_template_wires_toast_button_to_show_toast(client, db):
    # 検証は描画結果側（GET /component-catalog の応答）で行う。
    # テンプレートソース内のリテラルを要求すると、注記を他節と
    # 共通の spec マクロで書く形（ラベルはマクロ定義側にある）を
    # 固定できなくなってしまうため、ソースではなく描画結果で
    # 節・注記・配線が見えることを固定する。
    r = client.get(PAGE_PATH)
    assert r.status_code == 200, (PAGE_PATH, r.status_code)
    page = r.text
    assert 'id="catalog-show-toast"' in page, (
        "部品見本ページに id=\"catalog-show-toast\" の見本ボタンが"
        "ありません"
    )
    # ボタンのクリックが showToast の呼び出しに繋がっていること。
    # base.html の共通スクリプトにある定義（function showToast(message)）
    # ではなく、見本ページ側の呼び出し（文字列引数付き）が
    # 描画結果に含まれていることを固定する。
    assert re.search(r"showToast\s*\(\s*'", page), (
        "部品見本ページに showToast の呼び出しがありません"
        "（見本ボタンを押すと showToast を呼ぶ形であること）"
    )
    assert "catalog-show-toast" in page and re.search(
        r"catalog-show-toast[\s\S]{0,200}?showToast\s*\(", page
    ), (
        "見本ボタン catalog-show-toast と showToast の呼び出しが"
        "結び付いていません"
    )
    # 用途とパラメータの注記は spec マクロの形式（用途：…／
    # パラメータ：…）で、トーストの節の中に描かれていること。
    toast_at = page.find("トースト")
    assert toast_at != -1, "部品見本ページに「トースト」の節がありません"
    window = page[max(0, toast_at - 2000):toast_at + 4000]
    assert "用途：" in window and "パラメータ：" in window, (
        "「トースト」の節に spec マクロ形式の用途とパラメータの"
        "注記がありません"
    )
    assert "操作の成功など、読み返しが要らない軽い結果を伝える" in window, (
        "「トースト」の節の注記に用途の内容がありません"
    )
    assert "showToast(message)" in window, (
        "「トースト」の節の注記にパラメータの内容がありません"
    )
