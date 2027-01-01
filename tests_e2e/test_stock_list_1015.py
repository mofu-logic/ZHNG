"""Issue #1015: 「銘柄一覧」統合の操作スモークテスト。

タブで4モード（保有／優待／購入候補／すべて）を実際に行き来し、
母集団・主アクション・CSV ダウンロード・候補登録が完了まで通る
ことと、フィルタ・列表示がモードごとに保持され「フィルタを
クリア」が現モード分だけを消すことを実ブラウザで固定する。

シード（tests_e2e/conftest.py）: 保有3件（1111 優待あり／
2222 優待未設定／3333 優待行なし）。候補はテスト側で足す。
主表は見出しに「銘柄コード」を持つ表として探し、表 id の名前
自体には依存しない（保有／購入候補の既存 id は単体テスト側で
固定する）。
"""
import psycopg
from playwright.sync_api import expect

from helpers import dialog_ok

MODES = [
    ("保有", "/stocks/holdings"),
    ("優待", "/stocks/benefits"),
    ("購入候補", "/stocks/candidates"),
    ("すべて", "/stocks/all"),
]


def _seed_candidates(db_url):
    """1111 を保有かつ候補、4444 を候補のみにする。"""
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code, priority) VALUES"
            " ('1111', 'A'), ('4444', 'B')")
        conn.execute(
            "INSERT INTO stock_judgments(code, policy, target_price)"
            " VALUES ('1111', '配当', 900), ('4444', '優待', 1500)")
        conn.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES ('5555', '新規候補工業', '東証')")
        conn.commit()


def _main_table(page):
    """銘柄コード列を持つ主表の locator。

    モード遷移直後は View Transitions の描画待ちで DOM が空に
    見えることがあるため、表が出るまで待ってから探す。
    """
    page.wait_for_selector("table", timeout=5000)
    table_id = page.evaluate(
        """() => {
          for (const table of document.querySelectorAll('table')) {
            const labels = [...table.querySelectorAll('thead th')]
              .map(th => th.textContent.replace(/ [▲▼]$/, '').trim());
            if (labels.includes('銘柄コード')) return table.id;
          }
          return null;
        }""")
    assert table_id, "銘柄コード列のある表がありません"
    return page.locator(f"#{table_id}")


def _rows(page):
    return _main_table(page).locator("tbody tr")


def _visible_headers(page):
    return page.evaluate(
        """() => {
          for (const table of document.querySelectorAll('table')) {
            const ths = [...table.querySelectorAll('thead th')];
            const labels = ths.map(
              th => th.textContent.replace(/ [▲▼]$/, '').trim());
            if (!labels.includes('銘柄コード')) continue;
            return ths
              .filter(th => th.offsetParent !== null
                            || getComputedStyle(th).display !== 'none')
              .map(th => th.textContent
                .replace(/ [▲▼]$/, '').trim());
          }
          return [];
        }""")


def _header(page, name):
    idx = page.evaluate(
        """(name) => {
          for (const table of document.querySelectorAll('table')) {
            const ths = [...table.querySelectorAll('thead th')];
            const labels = ths.map(
              th => th.textContent.replace(/ [▲▼]$/, '').trim());
            if (!labels.includes('銘柄コード')) continue;
            return labels.indexOf(name);
          }
          return -1;
        }""", name)
    assert idx >= 0, name
    return _main_table(page).locator(f"thead th >> nth={idx}")


def _tab(page, label):
    return page.locator("main").get_by_role(
        "link", name=label, exact=True)


def test_stock_list_tabs_modes_and_actions(page, app_server, db_url):
    _seed_candidates(db_url)
    # トップは保有モードへリダイレクトされる。
    page.goto(app_server + "/")
    expect(page).to_have_url(app_server + "/stocks/holdings")
    # メニューは「銘柄一覧」1項目（旧2項目は無い）。
    sidebar = page.locator("#sidebar")
    expect(sidebar.get_by_role(
        "link", name="銘柄一覧", exact=True)).to_be_visible()
    expect(sidebar.get_by_role(
        "link", name="保有銘柄一覧", exact=True)).to_have_count(0)
    expect(sidebar.get_by_role(
        "link", name="購入候補", exact=True)).to_have_count(0)
    # タブは保有／優待／購入候補／すべての順。
    tab_labels = page.evaluate(
        """() => [...document.querySelectorAll('main a, main button')]
          .map(el => el.textContent.trim())
          .filter(text => ['保有', '優待', '購入候補', 'すべて']
            .includes(text))""")
    assert tab_labels == [label for label, _path in MODES]

    # 保有: 3行・投資信託・保有の主アクション。KPIは無い（#1021）。
    expect(_rows(page)).to_have_count(3)
    expect(page.locator("#holdings-kpis")).to_be_hidden()
    expect(page.locator(
        "#investment-trusts-section")).to_be_visible()
    expect(page.get_by_role(
        "button", name="保有銘柄の追加", exact=True)).to_be_visible()
    expect(page.get_by_role(
        "button", name="保有銘柄のインポート",
        exact=True)).to_be_visible()

    # 優待: 保有かつ優待あり（1111）だけ。KPI・投資信託・
    # 主アクションは無い。CSV は表示列だけで操作列を含まない。
    _tab(page, "優待").click()
    expect(page).to_have_url(app_server + "/stocks/benefits")
    expect(_rows(page)).to_have_count(1)
    expect(_rows(page).first).to_contain_text("1111")
    expect(page.locator("#holdings-kpis")).to_be_hidden()
    expect(page.locator(
        "#investment-trusts-section")).to_be_hidden()
    expect(page.get_by_role(
        "button", name="保有銘柄の追加", exact=True)).to_be_hidden()
    expect(page.get_by_role(
        "button", name="候補に登録", exact=True)).to_be_hidden()
    with page.expect_download() as download_info:
        page.get_by_role(
            "button", name="CSVエクスポート", exact=True).click()
    download = download_info.value
    csv_text = download.path().read_text(encoding="utf-8-sig")
    assert "1111" in csv_text and "2222" not in csv_text
    assert "操作" not in csv_text.splitlines()[0]
    assert "権利確定月" in csv_text.splitlines()[0]

    # 購入候補: 1111・4444。候補登録フォームがあり KPI は無い。
    _tab(page, "購入候補").click()
    expect(page).to_have_url(app_server + "/stocks/candidates")
    expect(_rows(page)).to_have_count(2)
    expect(page.locator("#candidate-code")).to_be_visible()
    expect(page.locator("#holdings-kpis")).to_be_hidden()

    # すべて: 保有3行＋候補のみ4444（1111 は重複しない）。
    # 現在値の直後に希望購入価格・優先度。
    _tab(page, "すべて").click()
    expect(page).to_have_url(app_server + "/stocks/all")
    expect(_rows(page)).to_have_count(4)
    headers = _visible_headers(page)
    idx = headers.index("現在値")
    assert headers[idx + 1:idx + 3] == ["希望購入価格", "優先度"]
    row_1111 = _rows(page).filter(has_text="1111")
    expect(row_1111).to_have_count(1)
    expect(row_1111).to_contain_text("900")
    expect(page.locator("#holdings-kpis")).to_be_hidden()
    expect(page.get_by_role(
        "button", name="保有銘柄の追加", exact=True)).to_be_visible()
    expect(page.locator("#candidate-code")).to_be_visible()

    # すべてモードでも候補登録が完了まで通る。
    page.locator("#candidate-code").fill("5555")
    expect(page.locator("#candidate-submit")).to_be_enabled()
    page.locator("#candidate-submit").click()
    dialog_ok(page).click()
    expect(_rows(page)).to_have_count(5)
    expect(_rows(page).filter(has_text="5555")).to_have_count(1)


def test_filter_and_columns_kept_per_mode(page, app_server, db_url):
    _seed_candidates(db_url)
    # 保有で検索フィルタを付けて保持される。
    page.goto(app_server + "/stocks/holdings")
    expect(_rows(page)).to_have_count(3)
    page.locator("#f-q").fill("2222")
    expect(_rows(page)).to_have_count(1)
    page.reload()
    expect(page.locator("#f-q")).to_have_value("2222")
    expect(_rows(page)).to_have_count(1)

    # 優待は保有のフィルタに影響されず、自分のフィルタを持つ。
    _tab(page, "優待").click()
    expect(page).to_have_url(app_server + "/stocks/benefits")
    expect(_rows(page)).to_have_count(1)
    expect(_rows(page).first).to_contain_text("1111")
    page.locator("#f-q").fill("9999")
    expect(_rows(page)).to_have_count(0)
    page.reload()
    expect(_rows(page)).to_have_count(0)

    # すべても独立。候補のみの 4444 で絞る。
    _tab(page, "すべて").click()
    expect(_rows(page)).to_have_count(4)
    page.locator("#f-q").fill("4444")
    expect(_rows(page)).to_have_count(1)

    # 購入候補は優先度フィルタを保持する。
    _tab(page, "購入候補").click()
    expect(_rows(page)).to_have_count(2)
    page.locator("#cf-priority").select_option("A")
    expect(_rows(page)).to_have_count(1)
    page.reload()
    expect(page.locator("#cf-priority")).to_have_value("A")
    expect(_rows(page)).to_have_count(1)

    # 保有でクリアしても現モード分だけ消える。
    _tab(page, "保有").click()
    expect(page.locator("#f-q")).to_have_value("2222")
    page.get_by_role(
        "button", name="フィルタをクリア", exact=True).click()
    expect(_rows(page)).to_have_count(3)
    page.reload()
    expect(page.locator("#f-q")).to_have_value("")
    expect(_rows(page)).to_have_count(3)
    _tab(page, "優待").click()
    expect(_rows(page)).to_have_count(0)
    _tab(page, "すべて").click()
    expect(_rows(page)).to_have_count(1)
    _tab(page, "購入候補").click()
    expect(_rows(page)).to_have_count(1)

    # 列表示もモードごとに保持される: 保有で証券会社を隠しても
    # すべてでは出たまま。購入候補でメモを隠すと開き直しても隠れる。
    _tab(page, "保有").click()
    page.get_by_role(
        "button", name="フィルタをクリア", exact=True).click()
    expect(_rows(page)).to_have_count(3)
    _hide_column(page, "証券会社")
    expect(_header(page, "証券会社")).to_be_hidden()
    page.reload()
    expect(_header(page, "証券会社")).to_be_hidden()
    _tab(page, "すべて").click()
    page.get_by_role(
        "button", name="フィルタをクリア", exact=True).click()
    expect(_rows(page)).to_have_count(4)
    expect(_header(page, "証券会社")).to_be_visible()
    _tab(page, "購入候補").click()
    page.get_by_role(
        "button", name="フィルタをクリア", exact=True).click()
    expect(_rows(page)).to_have_count(2)
    _hide_column(page, "メモ")
    expect(_header(page, "メモ")).to_be_hidden()
    page.reload()
    expect(_header(page, "メモ")).to_be_hidden()


def _hide_column(page, name):
    page.locator(
        "button[data-column-toggle-btn]:visible").first.click()
    panel = page.locator("[data-column-toggle-panel]:visible").first
    expect(panel).to_be_visible()
    panel.locator("label", has_text=name).locator(
        "input[type=checkbox]").uncheck()
