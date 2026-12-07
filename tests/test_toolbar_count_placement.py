"""ツールバー行の件数表示の配置: 対象4画面の件数は .tbltoolbar の左端に置く。

仕様（画面仕様の書き換え PR #339 で見つかった食い違いの是正）:

- 型（DESIGN.md「表の仕様」のツールバー行、および各画面仕様）は
  「表の直上に共通ツールバー行（.tbltoolbar）を置き、左端＝件数表示
  （.fcount）、右端＝表への操作」と定める。
- 先行する正しい形: 購入候補（candidates.html）と保有イベント
  （holding_events.html）は、テンプレート自体が
  ``<div class="tbltoolbar"><span class="fcount" …></span></div>``
  の形で件数表示をツールバー行の左端に置いている（変更しない）。
- 対象4画面では、現状はサーバ描画される HTML の時点で件数表示が
  単独の div 行（``<div><span class="fcount" …></span></div>``）に
  あり、ツールバー行の中に無い:
  - 保有銘柄一覧（/、dashboard.html、id="f-count"）
  - 配当・優待マスタ（/master、master.html、id="mf-count"）
  - 優待メモ（/benefit-memos、benefit_memos.html、id="memo-count"）
  - 注文と株式イベント（/orders-and-stock-events、orders.html、
    買い id="buys-count"／売り id="sales-count"／
    株式イベント id="stock-events-count" の3表それぞれ）
- 求める最終形: 対象4画面（注文と株式イベントは3表すべて）でも、
  サーバ描画 HTML の時点で件数表示が .tbltoolbar の中（左端）に
  置かれていること。件数表示の文言・id・クラス（.fcount）は
  変えない。base.html の共通スクリプトの振る舞い（ツールバーの
  動的構築と .fcount の取り込み）は変更対象ではない。

Contract -- the names and wiring these tests pin (in the style of
tests/test_sort_toolbar_229.py, which pins the candidates static
toolbar by its literal template form, and of the BeautifulSoup
structural checks in tests/test_issue295_headings_small_fixes.py):

- サーバ描画 HTML: 各件数表示は ``span.fcount``（id は上記）で
  ちょうど1件だけ存在し、その親要素が ``div.tbltoolbar`` であり、
  ツールバー行の最初の要素子（左端）であること。そのツールバー行の
  次の要素兄弟がその表の ``div.tblwrap`` であること（表の直上）。
  件数表示の文言は「データ数：…件」のままであること。
- テンプレート原文: 対象テンプレートは
  ``<div class="tbltoolbar"><span class="fcount" id="…">`` の
  リテラル形を持ち、単独の div 行
  ``<div><span class="fcount" id="…">`` を持たないこと。

Red / Green against the pre-change code:

- Red: 対象4画面（注文と株式イベントは3件）のサーバ描画・原文の
  検証はすべて失敗する。現状の件数表示の親は class の無い単独の
  div で、.tbltoolbar ではないためであり、セットアップのエラー
  ではない。
- Green (regression pins, already true today and kept so):
  購入候補と保有イベントの件数表示は既に .tbltoolbar の左端に
  あり、この形が崩れていないこと。

留保: 既存の tests/test_sort_toolbar_229.py の
test_no_page_template_keeps_its_own_toolbar は、対象テンプレートが
``tbltoolbar`` を持たないことを前提にしている。実装工程で対象
テンプレートに静的な .tbltoolbar が入ると、その例外リストの
見直しが要る（candidates.html／holding_events.html の前例と同様）。
このファイルではその既存テストは変更しない。
"""
import re
from pathlib import Path

from bs4 import BeautifulSoup

from conftest import seed_settings

TEMPLATES_DIR = (
    Path(__file__).resolve().parent.parent / "web" / "app" / "templates"
)

# (path, template file, count id) for the single-table target pages.
TARGET_PAGES = [
    ("/", "dashboard.html", "f-count"),
    ("/master", "master.html", "mf-count"),
    ("/benefit-memos", "benefit_memos.html", "memo-count"),
]

ORDERS_PATH = "/orders-and-stock-events"
ORDERS_TEMPLATE = "orders.html"
ORDERS_COUNT_IDS = ["buys-count", "sales-count", "stock-events-count"]

# Pages already in the correct form; regression pins only.
CORRECT_PAGES = [
    ("/candidates", "candidates.html", "cand-count"),
    ("/holding-events", "holding_events.html", "he-count"),
]


def _assert_count_at_left_end_of_tbltoolbar(page_html, count_id):
    soup = BeautifulSoup(page_html, "html.parser")
    spans = soup.find_all("span", id=count_id)
    assert len(spans) == 1, count_id
    span = spans[0]
    # 文言・id・クラス（.fcount）は変えない。
    assert "fcount" in (span.get("class") or []), count_id
    assert span.get_text().strip().startswith("データ数："), count_id
    # 親がツールバー行であること。
    toolbar = span.parent
    assert toolbar is not None and toolbar.name == "div", count_id
    assert "tbltoolbar" in (toolbar.get("class") or []), (
        f"{count_id}: 件数表示の親は .tbltoolbar ではなく "
        f"{toolbar.get('class')!r} です"
    )
    # 左端: ツールバー行の最初の要素子が件数表示であること。
    element_children = [
        child for child in toolbar.children if getattr(child, "name", None)
    ]
    assert element_children and element_children[0] is span, count_id
    # 表の直上: ツールバー行の次の要素兄弟が表の .tblwrap であること。
    wrapper = toolbar.find_next_sibling()
    assert wrapper is not None and wrapper.name == "div", count_id
    assert "tblwrap" in (wrapper.get("class") or []), count_id


def _template_src(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _assert_template_places_count_inside_tbltoolbar(src, count_id):
    pattern = (
        r'<div class="tbltoolbar"><span class="fcount" id="'
        + re.escape(count_id)
        + r'">'
    )
    m = re.search(pattern, src)
    assert m, f"{count_id}: static .tbltoolbar with the count at its left end missing"
    assert src.count(f'id="{count_id}"') == 1, count_id
    # そのツールバー行が表（.tblwrap）より前にあること。
    tblwrap_at = src.find('<div class="tblwrap"', m.end())
    assert tblwrap_at > m.start(), count_id
    # 単独の div 行の形が残っていないこと。
    assert f'<div><span class="fcount" id="{count_id}">' not in src, count_id


# ------------------------------------------- server-rendered HTML


def test_dashboard_count_is_at_left_end_of_tbltoolbar(client, db):
    seed_settings(db)
    _assert_count_at_left_end_of_tbltoolbar(client.get("/").text, "f-count")


def test_master_count_is_at_left_end_of_tbltoolbar(client, db):
    seed_settings(db)
    _assert_count_at_left_end_of_tbltoolbar(
        client.get("/master").text, "mf-count"
    )


def test_benefit_memos_count_is_at_left_end_of_tbltoolbar(client, db):
    seed_settings(db)
    _assert_count_at_left_end_of_tbltoolbar(
        client.get("/benefit-memos").text, "memo-count"
    )


def test_orders_buys_count_is_at_left_end_of_tbltoolbar(client, db):
    seed_settings(db)
    _assert_count_at_left_end_of_tbltoolbar(
        client.get(ORDERS_PATH).text, "buys-count"
    )


def test_orders_sales_count_is_at_left_end_of_tbltoolbar(client, db):
    seed_settings(db)
    _assert_count_at_left_end_of_tbltoolbar(
        client.get(ORDERS_PATH).text, "sales-count"
    )


def test_orders_stock_events_count_is_at_left_end_of_tbltoolbar(
    client, db
):
    seed_settings(db)
    _assert_count_at_left_end_of_tbltoolbar(
        client.get(ORDERS_PATH).text, "stock-events-count"
    )


def test_correct_pages_keep_count_at_left_end_of_tbltoolbar(client, db):
    # Regression pin (already true today): 購入候補と保有イベントは
    # 変更しない正しい形を保つ。
    seed_settings(db)
    for path, _template, count_id in CORRECT_PAGES:
        _assert_count_at_left_end_of_tbltoolbar(
            client.get(path).text, count_id
        )


# ------------------------------------------------ template source


def test_dashboard_template_places_count_inside_tbltoolbar():
    _assert_template_places_count_inside_tbltoolbar(
        _template_src("dashboard.html"), "f-count"
    )


def test_master_template_places_count_inside_tbltoolbar():
    _assert_template_places_count_inside_tbltoolbar(
        _template_src("master.html"), "mf-count"
    )


def test_benefit_memos_template_places_count_inside_tbltoolbar():
    _assert_template_places_count_inside_tbltoolbar(
        _template_src("benefit_memos.html"), "memo-count"
    )


def test_orders_template_places_all_counts_inside_tbltoolbar():
    src = _template_src(ORDERS_TEMPLATE)
    for count_id in ORDERS_COUNT_IDS:
        _assert_template_places_count_inside_tbltoolbar(src, count_id)


def test_correct_templates_keep_static_tbltoolbar():
    # Regression pin (already true today), in the literal form used
    # by test_sort_toolbar_229.py for candidates.html.
    for _path, template, count_id in CORRECT_PAGES:
        src = _template_src(template)
        m = re.search(
            r'<div class="tbltoolbar"><span class="fcount" id="'
            + re.escape(count_id)
            + r'">',
            src,
        )
        assert m, template
        assert src.count(f'id="{count_id}"') == 1, template
