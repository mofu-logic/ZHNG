"""部品見本ページ（Issue #271）の期待する振る舞い。

仕様の正は Issue #271 本文＋コメントと、着手時に与えられた決定事項:

- GET /component-catalog が 200 でページ全体を返す。ルートは
  画面系ルート（web/app/routes/pages/）に置く。
- ページには DESIGN.md 第6節「部品目録」の部品の節がある:
  カラー／タイポグラフィ／ボタン／入力欄・スイッチ・
  チェックボックス・方針チェックボックス／タグ／タブ／
  KPIカード／フィルタ／表（ツールバー行・件数表示を含む）／
  ダイアログ／ツールチップ／注記／空状態／進捗表示。
  各部品には用途とパラメータが分かるラベルを添える。
- 実際の部品（Jinja マクロ・CSS・base.html の共通スクリプト）で
  描画する。メモ表示は共通マクロ memo_tip の実物（20字超は
  先頭20字＋「…」で省略し、全文が data-tip に入る）、銘柄コードは
  code_link マクロの実物（Yahoo リンク＋rel="noopener noreferrer"）。
- ボタンは属性対応表の6分類（ページの主アクション／ページの
  副アクション／表の行内（通常）／表の行内（危険）／ダイアログの
  確定／ダイアログの取消）が見分けられる形で並ぶ。タグは通常と
  注意喚起（.tag.attention）の両方がある。
- 件数表示は表の仕様（クラス）の標準文言「データ数：〇〇件」で
  ツールバー行の左端に出る。
- 表の見本は実働させる: GET /component-catalog/rows が見本
  データの行フラグメント（<tr> 群）を返し、絞り込み・並べ替えは
  サーバ側で行う。絞り込み結果が0件なら「選択した条件に合う
  〜はありません。」の空状態の行を返す。
- サイドバー（base.html のナビ）に /component-catalog への
  リンクは無い。

クエリの名前は既存の行フラグメント（#262）の慣例に従う:
  絞り込みの検索語は q、ソートは sort（列キー）／dir（asc／desc）。
見本データの具体的な値（銘柄名・コード・メモの文面）は仕様で
固定されていないため、テストは値そのものを固定せず、エンド
ポイントが返した内容から期待値を組み立てる（コードでの絞り
込み、data-tip と表示文字列の対応、昇順と降順の逆転など）。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PAGES_ROUTES_DIR = REPO_ROOT / "web" / "app" / "routes" / "pages"

PAGE_PATH = "/component-catalog"
ROWS_PATH = "/component-catalog/rows"

# DESIGN.md 第6節の部品のうち、見本ページに節があるべきもの
# （着手時の決定事項の列挙どおり）。
SECTION_KEYWORDS = [
    "カラー",
    "タイポグラフィ",
    "ボタン",
    "入力欄",
    "スイッチ",
    "チェックボックス",
    "方針",
    "タグ",
    "タブ",
    "KPI",
    "フィルタ",
    "表",
    "ダイアログ",
    "ツールチップ",
    "注記",
    "空状態",
    "進捗表示",
]

YAHOO_LINK_RE = re.compile(
    r'<a href="https://finance\.yahoo\.co\.jp/quote/([^"]+)"'
    r'[^>]*rel="noopener noreferrer"[^>]*>([^<]+)</a>'
)


def _page(client):
    r = client.get(PAGE_PATH)
    assert r.status_code == 200, (PAGE_PATH, r.status_code)
    return r.text


def _rows(client, **params):
    r = client.get(ROWS_PATH, params=params)
    assert r.status_code == 200, (ROWS_PATH, params, r.status_code)
    return r.text


def _data_rows(fragment):
    """行フラグメントからデータ行（空状態の行を除く <tr>）を取り出す。"""
    rows = re.findall(r"<tr\b.*?</tr>", fragment, re.S)
    return [row for row in rows if "はありません。" not in row]


def _row_text(row):
    return " ".join(re.sub(r"<[^>]+>", " ", row).split())


# ------------------------------------------------------------------ ページ


def test_catalog_page_returns_full_page(client):
    page = _page(client)
    # base.html で描画したページ全体であること（共通スクリプト・
    # スタイル・サイドバーの骨格が base から届く）。
    assert "/static/app.css" in page
    assert 'id="sidebar"' in page


def test_catalog_route_lives_in_pages_routes():
    sources = [
        p.read_text(encoding="utf-8")
        for p in PAGES_ROUTES_DIR.glob("*.py")
    ]
    assert any(f'"{PAGE_PATH}"' in src for src in sources), (
        "画面系ルート（routes/pages/）に /component-catalog の "
        "ルートがありません"
    )
    assert any(f'"{ROWS_PATH}"' in src for src in sources), (
        "画面系ルート（routes/pages/）に /component-catalog/rows の "
        "ルートがありません"
    )


def test_catalog_is_not_linked_from_sidebar(client):
    page = _page(client)
    m = re.search(r'<nav id="sidebar">.*?</nav>', page, re.S)
    assert m, "ページにサイドバー（base.html のナビ）がありません"
    assert PAGE_PATH not in m.group(0), (
        "サイドバーに /component-catalog へのリンクがあります"
    )


def test_catalog_has_all_component_sections(client):
    page = _page(client)
    missing = [kw for kw in SECTION_KEYWORDS if kw not in page]
    assert not missing, f"部品の節が見当たりません: {missing}"


def test_catalog_sections_carry_usage_and_parameter_labels(client):
    page = _page(client)
    # 各部品に用途とパラメータが分かるラベルを添える（決定事項）。
    # 部品の節の数に対して極端に少ない場合はラベル付けが
    # されていないとみなす。
    assert page.count("用途") >= 5, page.count("用途")
    assert page.count("パラメータ") >= 5, page.count("パラメータ")


def test_catalog_color_section_uses_design_token_names(client):
    # DESIGN.md 第2節: 色は意味で名前を付け、画面側は意味名だけを使う。
    page = _page(client)
    for token in ("ink", "navy", "surface"):
        assert token in page, token


# ------------------------------------------------------------------ ボタン


def _buttons(html):
    return re.findall(r"<button\b[^>]*>", html)


def _button_classes(tag):
    m = re.search(r'class="([^"]*)"', tag)
    return m.group(1).split() if m else []


def test_catalog_button_categories_are_distinguishable(client):
    page = _page(client)
    main_area = page[page.find("<main"):]
    buttons = _buttons(main_area)
    assert buttons, "見本ページにボタンがありません"
    # ページの主アクション: 型クラスを持たない素の button
    # （app.css の button ルール＝navy 背景がそのまま効く）。
    assert any(not _button_classes(tag) for tag in buttons), buttons
    # ページの副アクション: button.sub。
    assert any("sub" in _button_classes(tag) for tag in buttons), buttons
    # 表の行内（通常）: .rowbtn。
    assert any("rowbtn" in _button_classes(tag) for tag in buttons), buttons
    # 表の行内（危険）: .delbtn／.cancelbtn。
    assert any(
        {"delbtn", "cancelbtn"} & set(_button_classes(tag))
        for tag in buttons
    ), buttons


def test_catalog_dialog_sample_has_confirm_and_cancel(client):
    page = _page(client)
    m = re.search(
        r'<div class="dlg-overlay".*?</div>\s*</div>', page, re.S
    )
    assert m, "ダイアログの見本（.dlg-overlay）がありません"
    dialog = m.group(0)
    assert 'class="dlg"' in dialog or " dlg" in dialog
    buttons = _buttons(dialog)
    # ダイアログの取消: .dlg-cancel。
    assert any(
        "dlg-cancel" in _button_classes(tag) for tag in buttons
    ), buttons
    # ダイアログの確定: 取消以外のボタンが確定として並ぶ。
    assert any(
        "dlg-cancel" not in _button_classes(tag) for tag in buttons
    ), buttons


# ------------------------------------------------------- その他の部品の節


def test_catalog_tag_normal_and_attention(client):
    page = _page(client)
    assert re.search(r'class="tag"', page), "通常のタグがありません"
    assert re.search(r'class="tag attention"', page), (
        "注意喚起のタグ（.tag.attention）がありません"
    )


def test_catalog_tabs_with_active_tab(client):
    page = _page(client)
    assert 'class="tabs"' in page
    assert re.search(r'class="tab active"', page) or re.search(
        r'class="tab[^"]* active"', page
    ), "選択中（navy 背景）のタブがありません"


def test_catalog_kpi_card_structure(client):
    page = _page(client)
    m = re.search(r'<div class="kpi">.*?</div>\s*</div>', page, re.S)
    assert m, "KPIカードの見本がありません"
    card = m.group(0)
    # ラベル／値／補足の3段（DESIGN.md 第6節 KPIカード）。
    assert 'class="k"' in card
    assert 'class="v"' in card
    assert 'class="t"' in card


def test_catalog_inputs_switch_checkbox_and_policy(client):
    page = _page(client)
    assert re.search(r'<input[^>]*type="text"', page), "入力欄がありません"
    # スイッチ: input.switch（設定画面のオン/オフ専用の型）。
    assert re.search(
        r'<input[^>]*type="checkbox"[^>]*class="[^"]*\bswitch\b', page
    ) or re.search(
        r'<input[^>]*class="[^"]*\bswitch\b[^"]*"[^>]*type="checkbox"',
        page,
    ), "スイッチ（input.switch）がありません"
    # 通常のチェックボックス（スイッチでないもの）もある。
    checkboxes = re.findall(r'<input[^>]*type="checkbox"[^>]*>', page)
    assert any("switch" not in tag for tag in checkboxes), checkboxes
    # 方針チェックボックス: 選択肢は「値上がり／配当／優待」の3つで
    # この並びが正（DESIGN.md 第6節）だが、選択肢の定義・生成は
    # base.html の共通スクリプト buildPolicyChecks にだけ置く決まり
    # のため、サーバ描画 HTML に選択肢ラベルは現れない。ここでは
    # 生成先のコンテナと生成の呼び出し（配線）を確認する形に調整
    # した（正典との矛盾の解消として、結果ファイルと PR 説明に残す）。
    assert 'id="catalog-policy-checks"' in page
    assert re.search(
        r"buildPolicyChecks\([^)]*catalog-policy-checks", page
    ), "buildPolicyChecks の呼び出し（配線）がありません"


def test_catalog_tooltip_note_and_empty_state_samples(client):
    page = _page(client)
    # ツールチップ: 「？」アイコン（.help）に data-tip。
    assert re.search(
        r'<span class="help"[^>]*data-tip="[^"]+"', page
    ), "ツールチップ（.help＋data-tip）の見本がありません"
    # 注記: .note。
    assert 'class="note"' in page
    # 空状態の見本: .note で「〜ありません。」の言い回し。
    assert re.search(
        r'<[^>]*class="[^"]*\bnote\b[^"]*"[^>]*>[^<]*ありません。', page
    ), "空状態の見本（.note＋「…ありません。」）がありません"


def test_catalog_progress_sample_shows_count(client):
    # 進捗表示: 状態行に件数（n／総数 件 完了）を出す
    # （DESIGN.md 第6節 進捗表示）。
    page = _page(client)
    assert re.search(r"\d+\s*／\s*\d+\s*件\s*完了", page), (
        "進捗表示の見本（n／総数 件 完了）がありません"
    )


# ------------------------------------------------------------------ 表の見本


def test_catalog_table_toolbar_count_at_left(client):
    page = _page(client)
    # 実画面（dashboard.html 等）と同じ構造で確認する:
    # .fcount は単独の div に入り、その div が表の .tblwrap の
    # 直前に置かれる。.tbltoolbar 自体はテンプレートに書かず、
    # base.html の共通スクリプトが生成して .fcount を左端に
    # 取り込む（tests/test_sort_toolbar_229.py のピンと同趣旨で、
    # サーバ描画 HTML のテンプレート由来部分に .tbltoolbar は無い）。
    m = re.search(
        r'<div><span class="fcount"[^>]*>データ数：(\d+)件</span></div>\s*'
        r'<div class="tblwrap">',
        page,
    )
    assert m, (
        ".fcount（データ数：〇〇件）が単独の div で表の .tblwrap の "
        "直前にありません"
    )
    # 件数は初期描画の見本データの行数と一致する。
    rows = _data_rows(_rows(client))
    assert int(m.group(1)) == len(rows), (m.group(1), len(rows))
    # 件数の連動（/rows の結果に応じた更新）はページ側スクリプトが
    # 担う: 差し替えた行数に合わせ、同じ #catalog-count 要素の
    # textContent を「データ数：N件」に更新する配線を確認する。
    # ブラウザ実行を伴う実描画はこの層では確認できないため、
    # ここでの確認範囲はサーバ描画の初期値と更新配線までとする。
    assert 'id="catalog-count"' in page
    assert "document.getElementById('catalog-count')" in page
    assert "catalogCount.textContent = 'データ数：'" in page


def test_catalog_table_marks_server_side_sort(client):
    page = _page(client)
    assert 'data-sort-mode="server"' in page, (
        "見本の表がサーバ側ソート（data-sort-mode=\"server\"）に "
        "なっていません"
    )
    assert re.search(
        r'<th class="[^"]*\bsortable\b[^"]*"[^>]*data-sort="[^"]+"', page
    ), "ソート可能な列（th.sortable＋data-sort）がありません"
    # 行の差し替え先として /component-catalog/rows を使う。
    assert ROWS_PATH in page


def test_catalog_filter_controls_present(client):
    page = _page(client)
    assert 'class="filters"' in page or 'class="filter-item"' in page, (
        "フィルタの見本がありません"
    )


# ------------------------------------------------------------- 行フラグメント


def test_rows_fragment_is_only_table_rows(client):
    fragment = _rows(client)
    assert "<html" not in fragment
    assert "<table" not in fragment
    rows = _data_rows(fragment)
    # 絞り込み・並べ替えの確認ができるよう見本は複数行ある。
    assert len(rows) >= 2, rows


def test_rows_use_code_link_macro_rendering(client):
    fragment = _rows(client)
    m = YAHOO_LINK_RE.search(fragment)
    assert m, (
        "見本の行に code_link マクロの描画（Yahoo リンク＋"
        'rel="noopener noreferrer"）がありません'
    )
    # リンク先のコードと表示文字列が一致する（マクロの契約）。
    assert m.group(1).startswith(m.group(2)), m.groups()


def test_rows_filter_by_search_word(client):
    fragment = _rows(client)
    m = YAHOO_LINK_RE.search(fragment)
    assert m, "絞り込みの前提となる銘柄コードの行がありません"
    code = m.group(2)
    filtered = _data_rows(_rows(client, q=code))
    assert filtered, "銘柄コードで絞り込んだ結果が0件です"
    assert all(code in row for row in filtered), filtered
    assert len(filtered) <= len(_data_rows(fragment))


def test_rows_filter_searches_only_name_and_code(client):
    # 検索欄の表示は「銘柄名・コード」であり、絞り込みの対象も
    # 銘柄名とコードだけであること（要対応-2）。現在値・方針・
    # メモの語では絞り込まれない。対象の語は見本データの値を
    # 固定せず、行フラグメントから組み立てる。
    rows = _data_rows(_rows(client))
    assert rows, "絞り込みの前提となる見本の行がありません"
    names_and_codes = ""
    candidates = []
    for row in rows:
        m = YAHOO_LINK_RE.search(row)
        assert m, row
        code = m.group(2)
        name_m = re.search(r'<span class="name">([^<]+)</span>', row)
        assert name_m, row
        names_and_codes += (code + name_m.group(1)).lower()
        price_m = re.search(r'data-v="([^"]+)"', row)
        if price_m:
            candidates.append(("現在値", price_m.group(1)))
        tip_m = re.search(r'data-tip="([^"]+)"', row)
        if tip_m:
            candidates.append(("メモ", tip_m.group(1)))
    # 方針の語（最初の行の4番目のセル）も対象外であること。
    policy_m = re.search(r"</td>\s*<td>([^<]+)</td>", rows[0])
    if policy_m:
        candidates.append(("方針", policy_m.group(1)))
    checked = 0
    for label, word in candidates:
        if word.lower() in names_and_codes:
            continue
        filtered = _data_rows(_rows(client, q=word))
        assert filtered == [], (
            f"{label}の語 {word!r} は銘柄名・コードではないため"
            f"絞り込みの対象外のはずですが、{len(filtered)}件返りました"
        )
        checked += 1
    assert checked >= 2, candidates
    # 対照: 銘柄名で絞り込むと、その銘柄の行が返る。
    first = rows[0]
    name = re.search(r'<span class="name">([^<]+)</span>', first).group(1)
    by_name = _data_rows(_rows(client, q=name))
    assert by_name, "銘柄名で絞り込んだ結果が0件です"
    assert all(name in row for row in by_name), by_name


def test_rows_filter_no_match_returns_empty_state_row(client):
    fragment = _rows(client, q="見本に存在しない語ZZZ9999")
    assert _data_rows(fragment) == [], fragment
    assert re.search(
        r"選択した条件に合う[^<]*はありません。", fragment
    ), fragment
    assert "note" in fragment, fragment


def test_rows_sort_asc_and_desc_are_reversed(client):
    page = _page(client)
    m = re.search(r'data-sort="([^"]+)"', page)
    assert m, "ページの表に data-sort の列キーがありません"
    key = m.group(1)
    asc = [_row_text(row) for row in _data_rows(_rows(client, sort=key, dir="asc"))]
    desc = [
        _row_text(row) for row in _data_rows(_rows(client, sort=key, dir="desc"))
    ]
    assert len(asc) >= 2, asc
    assert desc == asc[::-1], (key, asc, desc)


def test_memo_tip_truncates_long_memo_with_full_text_in_tip(client):
    # メモ表示は共通マクロ memo_tip の実物を使う: 20字超は
    # 先頭20字＋「…」で、全文が data-tip に入る。対象はページ
    # 本体と行フラグメントのどちらに出てもよい。
    combined = _page(client) + _rows(client)
    m = re.search(
        r'<span class="memo-tip" data-tip="([^"]+)">([^<]+)</span>',
        combined,
    )
    assert m, "memo_tip の描画（.memo-tip＋data-tip）がありません"
    full, shown = m.groups()
    assert len(full) > 20, full
    assert shown == full[:20] + "…", (full, shown)
