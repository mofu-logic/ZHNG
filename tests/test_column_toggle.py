"""表のカラム表示切り替え（新規共通機能）の期待する振る舞い（赤テスト）。

仕様の正本は docs/screens/stock-list.md「型パラメータ表」の
カラム表示切り替えの決定と、DESIGN.md 第6節「表の仕様（クラス）」:

- 表ごとにカラム単位で一時的な表示／非表示を切り替えられる。
- 識別列（保有銘柄一覧では銘柄コード・銘柄名）は固定で隠せない。
- 状態はページを開いている間だけの一時的なもの。保存しない
  （リロードで全列表示に戻る）。
- 「すべて表示に戻す」操作がある。
- 操作ボタンは表のツールバー行の右端（表への操作の場所）に置く。
- 適用画面は保有銘柄一覧（/）のみ。他画面には付けない。
- 部品見本ページ（/component-catalog）にも見本を置く。

実装の形（このテストで固定する目印）:

- 既存の共通基盤の流儀に合わせる。ソートは <table> の
  data-sort-mode="server" と列見出しの data-sort="キー" という
  data-* 属性で表が共通スクリプト（base.html）に名乗りを上げる
  形なので、カラム切り替えも同じ形にする:
  - 有効化する表は <table> に data-column-toggle 属性を付ける。
  - 固定（隠せない）列は列見出し <th> に data-column-fixed
    属性を付ける。
- 振る舞いそのもの（パネルの開閉・非表示の効き方・再描画への
  追随・リロードで戻ること）は tests_e2e/test_column_toggle.py
  が固定する。ここでは描画結果の目印だけを固定する。

流儀は tests/test_toast_component.py（client/db フィクスチャで
描画結果を固定する）と tests/test_component_catalog_page.py に
合わせる。
"""
import re

HOLDINGS_PATH = "/"
MASTER_PATH = "/benefit-memos"
CATALOG_PATH = "/component-catalog"

FIXED_COLUMNS = ["銘柄コード", "銘柄名"]
TOGGLEABLE_COLUMN = "証券会社"


def _table_region(page, table_id):
    """指定 id の <table>…</table> の範囲を切り出す。"""
    m = re.search(
        rf'<table[^>]*\bid="{table_id}"[^>]*>.*?</table>',
        page,
        re.DOTALL,
    )
    assert m, f'id="{table_id}" の表がページにありません'
    return m.group(0)


def _table_tag(page, table_id):
    m = re.search(rf'<table[^>]*\bid="{table_id}"[^>]*>', page)
    assert m, f'id="{table_id}" の表がページにありません'
    return m.group(0)


def _headers(table_region):
    """列見出しを (属性文字列, 見出しテキスト) の列で返す。"""
    headers = []
    for attrs, inner in re.findall(
        r"<th\b([^>]*)>(.*?)</th>", table_region, re.DOTALL
    ):
        text = re.sub(r"<[^>]+>", "", inner).strip()
        text = re.sub(r"\s*[▲▼]$", "", text)
        headers.append((attrs, text))
    return headers


# ------------------------------------------------- 保有銘柄一覧


def test_holdings_table_opts_into_column_toggle(client, db):
    page = client.get(HOLDINGS_PATH).text
    tag = _table_tag(page, "holdings")
    assert "data-column-toggle" in tag, (
        "保有銘柄一覧の表 #holdings に data-column-toggle 属性が"
        "付いていません（カラム切り替えの有効化の目印）"
    )


def test_holdings_identity_columns_are_fixed(client, db):
    page = client.get(HOLDINGS_PATH).text
    headers = dict()
    for attrs, text in _headers(_table_region(page, "holdings")):
        headers.setdefault(text, attrs)
    for name in FIXED_COLUMNS:
        assert name in headers, f"列見出し「{name}」がありません"
        assert "data-column-fixed" in headers[name], (
            f"識別列「{name}」の列見出しに data-column-fixed 属性が"
            "付いていません（固定＝隠せない列の目印）"
        )


def test_holdings_toggleable_column_is_not_fixed(client, db):
    page = client.get(HOLDINGS_PATH).text
    headers = dict()
    for attrs, text in _headers(_table_region(page, "holdings")):
        headers.setdefault(text, attrs)
    assert TOGGLEABLE_COLUMN in headers, (
        f"列見出し「{TOGGLEABLE_COLUMN}」がありません"
    )
    assert "data-column-fixed" not in headers[TOGGLEABLE_COLUMN], (
        f"「{TOGGLEABLE_COLUMN}」は識別列ではないので"
        " data-column-fixed が付いていてはいけません"
        "（隠せる列であること）"
    )


# ------------------------------------------------- 他画面には付けない


def test_other_page_table_has_no_column_toggle(client, db):
    page = client.get(MASTER_PATH).text
    # 検証の範囲は表に限る。共通スクリプト（base.html）は全ページに
    # 配信されるため、目印の文字列自体はページ全体には現れる。
    # 仕様の「他画面の表には付けない」は、対象画面の表の範囲に
    # 目印が無いことと、カラム切り替えボタンがページに描画
    # されないことで検証する（保有側のテストと同じく表の範囲を
    # 切り出して見る）。
    region = _table_region(page, "benefit-memos")
    assert "data-column-toggle" not in region, (
        "優待メモ（/benefit-memos）の表に data-column-toggle が"
        "あります（適用画面は保有銘柄一覧・購入候補のみ）"
    )
    assert "data-column-fixed" not in region, (
        "優待メモ（/benefit-memos）の表に data-column-fixed が"
        "あります（適用画面は保有銘柄一覧・購入候補のみ）"
    )
    assert not re.search(r"<button[^>]*\bdata-column-toggle-btn\b", page), (
        "優待メモ（/benefit-memos）にカラム切り替えボタン"
        "（data-column-toggle-btn）があります"
        "（適用画面は保有銘柄一覧・購入候補のみ）"
    )


# ------------------------------------------------- 部品見本ページ


def test_catalog_page_has_column_toggle_section(client, db):
    r = client.get(CATALOG_PATH)
    assert r.status_code == 200, (CATALOG_PATH, r.status_code)
    page = r.text
    assert "カラム表示切り替え" in page, (
        "部品見本ページに「カラム表示切り替え」の節がありません"
    )
    # 見本は実物で描く（他部品の見本と同じ方針）: 見本の表にも
    # 有効化の目印が付いていること。
    assert re.search(
        r"<table[^>]*\bdata-column-toggle\b[^>]*>", page
    ), (
        "部品見本ページの見本の表に data-column-toggle 属性が"
        "付いていません"
    )
    # 見本にも固定列の目印があり、識別列を隠せないことが
    # 見本で確認できること。
    assert re.search(r"<th[^>]*\bdata-column-fixed\b[^>]*>", page), (
        "部品見本ページの見本に data-column-fixed の付いた"
        "列見出しがありません"
    )
