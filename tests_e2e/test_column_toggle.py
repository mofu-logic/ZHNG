"""表のカラム表示切り替えの実描画（E2E・赤テスト）。

仕様の正本は docs/screens/stock-list.md「型のパラメータ決定」の
カラム表示切り替えの決定と、DESIGN.md 第6節「表の仕様（クラス）」:

- 表ごとにカラム単位で一時的な表示／非表示を切り替えられる。
- 識別列（銘柄コード・銘柄名）は固定で隠せない。
- 状態はページを開いている間だけの一時的なもの。保存しない
  （リロードで全列表示に戻る）。
- 「すべて表示に戻す」操作がある。
- 操作ボタンは表のツールバー行の右端（表への操作の場所）に置く。
- 適用画面は保有銘柄一覧（/）のみ。

操作 UI の形（このテストで固定する）:

- ツールバー行（.tbltoolbar）の中に、カラム切り替えを開くボタン
  がある。ボタンは data-column-toggle-btn 属性を持ち、文言に
  「列の表示」を含む。
- ボタンを押すとパネル（data-column-toggle-panel 属性の要素）が
  開き、列ごとのチェックボックス（列名のラベル付き）が並ぶ。
  識別列のチェックボックスは無効化（disabled）されていて
  外せない。
- パネルには文言が「すべて表示に戻す」のボタンがあり、押すと
  隠した列がすべて戻る。
- 列を隠すと、その列の見出し（th）と各行のセル（td）が
  非表示になる。フィルタ等で表の行が再描画（部分更新）された
  後も、隠した列は隠れたままである。

目印の属性（data-column-toggle／data-column-fixed）は
tests/test_column_toggle.py が描画結果で固定する。
流儀は tests_e2e/test_toast_component.py と
tests_e2e/test_dashboard_filter_sort_262.py に合わせる。

シード（tests_e2e/conftest.py）: 1111 テスト電気／2222 サンプル
食品／3333 モデル銀行の3件の保有が入る。
"""

from playwright.sync_api import expect

TABLE = "#holdings"
ROWS = "#holdings tbody tr"
TOGGLE_BTN = ".tbltoolbar:has(#f-count) button[data-column-toggle-btn]"
PANEL = ".tbltoolbar:has(#f-count) [data-column-toggle-panel]"
RESET_BTN_TEXT = "モードの初期表示に戻す"

BROKER = "証券会社"
FIXED_COLUMNS = ["銘柄コード", "銘柄名"]


def _column_index(page, name):
    """見出しテキストから列の位置（0始まり）を返す。"""
    return page.evaluate(
        """(name) => {
          const ths = [...document.querySelectorAll('#holdings thead th')];
          return ths.findIndex(
            th => th.textContent.replace(/ [▲▼]$/, '').trim() === name);
        }""",
        name,
    )


def _header(page, name):
    idx = _column_index(page, name)
    assert idx >= 0, f"列見出し「{name}」が見つかりません"
    return page.locator(f"#holdings thead th >> nth={idx}")


def _first_row_cell(page, name):
    idx = _column_index(page, name)
    assert idx >= 0, f"列見出し「{name}」が見つかりません"
    return page.locator(f"#holdings tbody tr >> nth=0 >> td >> nth={idx}")


def _checkbox(page, name):
    """パネル内の、列名のラベルに付いたチェックボックス。"""
    label = page.locator(PANEL).locator("label", has_text=name)
    return label.locator("input[type=checkbox]")


def _open_panel(page, app_server):
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)
    page.click(TOGGLE_BTN)
    expect(page.locator(PANEL)).to_be_visible()


def test_toolbar_has_column_toggle_button(page, app_server):
    """ツールバー行の右端（表への操作の場所）に切り替えボタンがある。"""
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)

    btn = page.locator(TOGGLE_BTN)
    expect(btn).to_have_count(1)
    expect(btn).to_be_visible()
    assert "列の表示" in btn.inner_text(), (
        "カラム切り替えボタンの文言に「列の表示」が含まれていません"
    )

    # ツールバー行の中で、件数表示（左端）より右に置かれていること。
    box_btn = btn.bounding_box()
    box_count = page.locator("#f-count").bounding_box()
    assert box_btn is not None and box_count is not None
    assert box_btn["x"] > box_count["x"], (
        "カラム切り替えボタンが件数表示より右に置かれていません"
        "（ツールバー行の右端＝表への操作の場所であること）"
    )


def test_uncheck_hides_column_header_and_cells(page, app_server):
    """固定でない列のチェックを外すと見出しとセルが非表示になる。"""
    _open_panel(page, app_server)
    expect(_header(page, BROKER)).to_be_visible()

    _checkbox(page, BROKER).uncheck()

    expect(_header(page, BROKER)).to_be_hidden()
    expect(_first_row_cell(page, BROKER)).to_be_hidden()
    # 他の列は表示されたままであること。
    expect(_header(page, "株数")).to_be_visible()
    expect(_first_row_cell(page, "株数")).to_be_visible()


def test_identity_columns_cannot_be_unchecked(page, app_server):
    """識別列（銘柄コード・銘柄名）のチェックは無効化され外せない。"""
    _open_panel(page, app_server)
    for name in FIXED_COLUMNS:
        box = _checkbox(page, name)
        expect(box).to_be_checked()
        expect(box).to_be_disabled()
        expect(_header(page, name)).to_be_visible()


def test_reset_button_restores_all_columns(page, app_server):
    """「モードの初期表示に戻す」で隠した列が戻る。"""
    _open_panel(page, app_server)
    _checkbox(page, BROKER).uncheck()
    expect(_header(page, BROKER)).to_be_hidden()

    page.locator(PANEL).get_by_role(
        "button", name=RESET_BTN_TEXT, exact=True
    ).click()

    expect(_header(page, BROKER)).to_be_visible()
    expect(_first_row_cell(page, BROKER)).to_be_visible()
    expect(_checkbox(page, BROKER)).to_be_checked()


def test_reload_restores_all_columns(page, app_server):
    """状態は画面×モードごとに保存される（#956）: リロードしても
    隠した列は隠れたまま。"""
    _open_panel(page, app_server)
    _checkbox(page, BROKER).uncheck()
    expect(_header(page, BROKER)).to_be_hidden()

    page.reload()
    expect(page.locator(ROWS)).to_have_count(3)
    expect(_header(page, BROKER)).to_be_hidden()
    expect(_first_row_cell(page, BROKER)).to_be_hidden()

    # パネル側のチェックも保存どおり外れていること。
    page.click(TOGGLE_BTN)
    expect(page.locator(PANEL)).to_be_visible()
    expect(_checkbox(page, BROKER)).not_to_be_checked()


def test_hidden_column_stays_hidden_after_row_rerender(page, app_server):
    """フィルタで行が再描画された後も、隠した列は隠れたまま。"""
    _open_panel(page, app_server)
    _checkbox(page, BROKER).uncheck()
    expect(_header(page, BROKER)).to_be_hidden()

    # 検索フィルタでサーバから行を取り直して再描画させる
    # （テスト電気だけが残る）。
    page.locator("#f-q").fill("テスト")
    expect(page.locator(ROWS)).to_have_count(1)

    expect(_header(page, BROKER)).to_be_hidden()
    expect(_first_row_cell(page, BROKER)).to_be_hidden()
    expect(_header(page, "銘柄名")).to_be_visible()
