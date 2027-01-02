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
    # ページの副アクション: button.subbtn (Issue #295 で .sub から改名)。
    assert any("subbtn" in _button_classes(tag) for tag in buttons), buttons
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
        r'<dialog class="dlg".*?</dialog>', page, re.S
    )
    assert m, "ダイアログの見本（dialog.dlg）がありません"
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
    # 方針チェックボックス: 選択肢は「値上り／配当／優待」の3つで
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
    # ツールチップ: 「？」アイコン（.help）に data-tip、表示は
    # 共有 popover（#707）。見本の説明文も実物に追随している。
    assert re.search(
        r'<span class="help"[^>]*data-tip="[^"]+"[^>]*'
        r'aria-describedby="tooltip-popover"', page
    ), "ツールチップ（.help＋data-tip）の見本がありません"
    assert 'id="tooltip-popover" popover="manual"' in page
    assert "共有の popover 要素" in page, (
        "ツールチップ節の説明が popover 移行後の実物に合っていません"
    )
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
    # 実画面（dashboard.html 等）と同じ構造で確認する（#721）:
    # .fcount はサーバ描画の .tbltoolbar 行の左端に入り、その行が
    # 表の .tblwrap の直前に置かれる。共通スクリプトはその行を
    # 再利用してボタンを足すだけなので、表示後にずれない。
    m = re.search(
        r'<div class="tbltoolbar"><span class="fcount"[^>]*>データ数：(\d+)件</span></div>\s*'
        r'<div class="tblwrap">',
        page,
    )
    assert m, (
        ".fcount（データ数：〇〇件）が .tbltoolbar 行で表の .tblwrap の "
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
        r'<span class="memo-tip" tabindex="0" data-tip="([^"]+)" '
        r'aria-describedby="tooltip-popover">([^<]+)</span>',
        combined,
    )
    assert m, "memo_tip の描画（.memo-tip＋data-tip）がありません"
    full, shown = m.groups()
    assert len(full) > 20, full
    assert shown == full[:20] + "…", (full, shown)


# ------------------------------------------------------------- Issue #285
# 部品見本ページの不足3件（カラー全トークン／タイポグラフィの段階／
# アラートと結果・エラーの伝え方）の期待する振る舞い。
#
# 仕様の正は Issue #285 本文と DESIGN.md:
# - カラー: 第2節の19トークンすべてが見本に載る。
# - タイポグラフィ: 第3節の8段階すべてに見本の行がある。パラメータの
#   ラベルにも17px（ダイアログのタイトル、件数表示）が載る。見本の行は
#   17pxと14px（入力欄、注記、ラベル）も含む。
# - アラートと結果・エラーの伝え方: 第6節の部品「アラート」「結果表示」
#   に対応する専用の節がある。アラートは実物の形（見出し＋節の中身＋
#   表で一覧し、要点の強調に attention を使う）で見本データにより
#   描画される。結果・エラーは共通スクリプト（showDialog 等）の実物で、
#   成功の結果ダイアログと、失敗時にサーバの理由を示す形が確認できる。
# - 追加する節にも既存の節と同じく用途・パラメータのラベル
#   （spec マクロ）が付く。
# 見本データの具体的な値や新しい節の正確な見出し文は仕様で固定されて
# いないため、節の見出しに含まれる部品名と、節の中の構造・配線から
# 期待値を組み立てる（既存テストの流儀）。

ALL_COLOR_TOKENS = [
    "ink", "ink-sub", "ink-faint",
    "bg",
    "surface", "surface-hover", "surface-active", "surface-row-hover",
    "navy", "navy-mid", "navy-mid-hover",
    "border", "border-light", "border-input",
    "positive", "negative", "danger", "attention",
    "overlay",
]

TYPO_SIZES = ["23", "20", "18", "17", "16", "14.5", "14", "13"]


def _section_by_heading(page, *keywords):
    """見出し（h2／h3）に keywords をすべて含む節の本文を返す。

    節は見出しから次の見出し（h2／h3）までとする。見つからなければ
    空文字を返す（呼び出し側のアサートで節の不在として失敗させる）。
    """
    headings = list(re.finditer(r"<h[23][^>]*>(.*?)</h[23]>", page, re.S))
    for i, m in enumerate(headings):
        heading_text = re.sub(r"<[^>]+>", "", m.group(1))
        if all(kw in heading_text for kw in keywords):
            end = headings[i + 1].start() if i + 1 < len(headings) else len(page)
            return page[m.start():end]
    return ""


def _section_by_exact_h2(page, heading_text):
    """h2 のテキストが heading_text と完全一致する節の本文を返す。

    節はその h2 から次の h2 までとする。見つからなければ空文字を
    返す（呼び出し側のアサートで節の不在として失敗させる）。
    """
    headings = list(re.finditer(r"<h2[^>]*>(.*?)</h2>", page, re.S))
    for i, m in enumerate(headings):
        text = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        if text == heading_text:
            end = headings[i + 1].start() if i + 1 < len(headings) else len(page)
            return page[m.start():end]
    return ""


def _spec_label(section):
    """spec マクロの描画（用途：…／パラメータ：…の .note）を取り出す。"""
    m = re.search(r'<p class="note">用途：(.*?)</p>', section, re.S)
    return m.group(1) if m else ""


def _without_spec_label(section):
    return re.sub(r'<p class="note">用途：.*?</p>', "", section, flags=re.S)


def _plain_text(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_catalog_color_section_lists_all_19_design_tokens(client):
    # DESIGN.md 第2節の19トークンすべてがカラーの節に載ること。
    # トークン名の表示だけでなく、そのトークンの CSS 変数
    # （var(--color-<トークン>)）で描画していることまで確認する
    # （既存8件の見本の形: <span class="tag" style="background:
    # var(--color-ink)">ink</span>）。
    page = _page(client)
    section = _section_by_heading(page, "カラー")
    assert section, "カラーの節がありません"
    missing = []
    for token in ALL_COLOR_TOKENS:
        named = re.search(
            rf"(?<![\w-]){re.escape(token)}(?![\w-])", section
        )
        painted = f"var(--color-{token})" in section
        if not (named and painted):
            missing.append(token)
    assert not missing, (
        f"カラーの節に載っていないトークンがあります: {missing}"
    )


def test_catalog_typography_spec_label_includes_17px(client):
    # パラメータのラベル（spec マクロ）に17pxとその役割
    # （ダイアログのタイトル、件数表示）が載ること。
    page = _page(client)
    section = _section_by_heading(page, "タイポグラフィ")
    assert section, "タイポグラフィの節がありません"
    label = _spec_label(section)
    assert label, "タイポグラフィの節に用途・パラメータのラベルがありません"
    assert "17px" in label, label
    assert "ダイアログのタイトル" in label, label
    assert "件数表示" in label, label


def test_catalog_typography_sample_rows_cover_all_8_sizes(client):
    # 見本の行（パラメータのラベルを除いた節の中身）に、DESIGN.md
    # 第3節の8段階すべての行があること。
    page = _page(client)
    section = _section_by_heading(page, "タイポグラフィ")
    assert section, "タイポグラフィの節がありません"
    rows_area = _without_spec_label(section)
    missing = [
        size for size in TYPO_SIZES
        if not re.search(rf"(?<![\d.]){re.escape(size)}px", rows_area)
    ]
    assert not missing, (
        f"タイポグラフィの見本の行に無い段階があります: {missing}px"
    )


def test_catalog_typography_17_and_14_rows_name_their_roles(client):
    # 17pxの行はダイアログのタイトル・件数表示、14pxの行は入力欄・
    # 注記・ラベルの役割を示すこと（ラベルではなく見本の行側で）。
    page = _page(client)
    section = _section_by_heading(page, "タイポグラフィ")
    assert section, "タイポグラフィの節がありません"
    rows_text = _plain_text(_without_spec_label(section))
    for role in ("ダイアログのタイトル", "件数表示",
                 "入力欄", "注記", "ラベル"):
        assert role in rows_text, (
            f"タイポグラフィの見本の行に役割「{role}」がありません"
        )


def test_catalog_alert_section_exists_with_spec_label(client):
    # DESIGN.md 第6節の部品「アラート」に対応する専用の節があり、
    # 既存の節と同じく用途・パラメータのラベルが付くこと。
    page = _page(client)
    section = _section_by_heading(page, "アラート")
    assert section, "アラートの専用の節がありません"
    label = _spec_label(section)
    assert label, "アラートの節に用途・パラメータのラベルがありません"
    assert "パラメータ" in _plain_text(section), section


def test_catalog_alert_sample_is_table_with_attention_highlight(client):
    # アラートは実物の形で描画されること: 節の中身（.section-body）の
    # 中に表があり、見本データの行が入り、要点の強調に attention
    # （.attention クラス＝var(--color-attention)）を使う。
    # 実物は summary.html の優待期限アラート（見出し＋.section-body＋
    # .tblwrap の表、残り日数のセルが .attention）。
    page = _page(client)
    section = _section_by_heading(page, "アラート")
    assert section, "アラートの専用の節がありません"
    assert 'class="section-body"' in section, (
        "アラートの節に節の中身（.section-body）がありません"
    )
    assert "<table" in section, "アラートの見本に表がありません"
    rows = _data_rows(section)
    assert rows, "アラートの表に見本データの行がありません"
    assert any(_row_text(row) for row in rows), rows
    assert re.search(r'class="[^"]*\battention\b', section), (
        "アラートの要点の強調に attention が使われていません"
    )


def test_catalog_result_section_exists_with_spec_label(client):
    # DESIGN.md 第6節の部品「結果表示」に対応する、結果・エラー
    # の伝え方の専用の節があり、用途・パラメータのラベルが付くこと。
    # 節の中では、失敗時にサーバの理由を示すことが分かること。
    page = _page(client)
    section = _section_by_heading(page, "結果")
    assert section, "結果・エラーの伝え方の専用の節がありません"
    label = _spec_label(section)
    assert label, "結果表示の節に用途・パラメータのラベルがありません"
    text = _plain_text(section)
    assert "サーバ" in text and "理由" in text, (
        "結果表示の節に、失敗時にサーバの理由を示す旨がありません"
    )
    assert "エラー" in text or "失敗" in text, text


def _section_buttons(section):
    """節の中のボタン（id・ラベル）を取り出す。"""
    buttons = []
    for m in re.finditer(r"<button\b([^>]*)>(.*?)</button>", section, re.S):
        attrs, label_html = m.groups()
        id_m = re.search(r'id="([^"]+)"', attrs)
        buttons.append(
            (id_m.group(1) if id_m else "",
             _plain_text(label_html), attrs)
        )
    return buttons


def _wiring_chunk(page, element_id):
    """ページ側スクリプトでその要素 id を引く箇所の前後を取り出す。"""
    needle = f"getElementById('{element_id}')"
    idx = page.find(needle)
    if idx == -1:
        idx = page.find(f'getElementById("{element_id}")')
    if idx == -1:
        return ""
    return page[idx:idx + 1200]


def test_catalog_result_samples_use_show_dialog_for_success_and_failure(client):
    # 結果・エラーは共通スクリプトの実物で確認できる見本であること:
    # - 成功の見本ボタンがあり、その配線が showDialog で結果
    #   ダイアログを出す。
    # - 失敗の見本ボタンがあり、その配線がサーバの理由を示す形
    #   （apiFailureMessage／detail／apiJson のいずれか、共通
    #   スクリプトが detail を理由として出す経路）を含む。
    # 配線の確認は既存テストの流儀（要素 id を getElementById で
    # 引く箇所を見る）に従う。base.html 側の定義だけでは通らない
    # よう、見本ページ自身の配線を見る。
    page = _page(client)
    section = _section_by_heading(page, "結果")
    assert section, "結果・エラーの伝え方の専用の節がありません"
    buttons = _section_buttons(section)
    assert buttons, "結果表示の節に見本のボタンがありません"

    def _find(*words):
        for element_id, label, _attrs in buttons:
            haystack = element_id + " " + label
            if any(w in haystack for w in words):
                return element_id, label
        return None

    success = _find("成功", "success", "結果")
    assert success, (
        f"成功の結果ダイアログの見本ボタンがありません: {buttons}"
    )
    success_chunk = _wiring_chunk(page, success[0]) if success[0] else ""
    assert "showDialog" in success_chunk, (
        f"成功の見本（{success}）の配線に showDialog がありません"
    )

    failure = _find("失敗", "エラー", "error", "fail")
    assert failure, (
        f"失敗（エラー）の見本ボタンがありません: {buttons}"
    )
    assert failure != success, buttons
    failure_chunk = _wiring_chunk(page, failure[0]) if failure[0] else ""
    assert failure_chunk, (
        f"失敗の見本（{failure}）の配線（getElementById）がありません"
    )
    assert any(
        marker in failure_chunk
        for marker in ("apiFailureMessage", "detail", "apiJson")
    ), (
        "失敗の見本の配線に、サーバの理由を示す経路"
        "（apiFailureMessage／detail／apiJson）がありません: "
        f"{failure_chunk[:400]}"
    )
    assert "showDialog" in failure_chunk or "apiJson" in failure_chunk, (
        "失敗の見本は共通スクリプト（showDialog／apiJson）で"
        f"エラーを示す形になっていません: {failure_chunk[:400]}"
    )


# ------------------------------------------------- フィルタの型（#287）

# Issue #287 PR-1: 部品見本ページのフィルタを DESIGN.md のフィルタの
# 型（条件を変えたらその場で結果が差し替わり、ページ再読み込みは
# しない）に統一する。
# - 「絞り込む」ボタン（#catalog-filter-form 内）は無い。
# - 検索入力（#catalog-q）の変更で /component-catalog/rows を取得し、
#   行と件数表示をその場で差し替える。テキスト入力の発火は、キー入力
#   ごとの過剰なリクエストにならない形（change イベント、または
#   デバウンス付き input）にする。
# - Enter キー等でページ全体が再読み込みされる形を残さない。
# - 並べ替え（サーバ側ソート）や他の見本の振る舞いは変えない
#   （既存の test_catalog_table_marks_server_side_sort 等が引き続き担う）。


def _catalog_filter_form(page):
    m = re.search(
        r'<form[^>]*id="catalog-filter-form"[^>]*>(.*?)</form>',
        page, re.S,
    )
    assert m, "#catalog-filter-form がありません"
    return m.group(0), m.group(1)


def test_catalog_filter_has_no_filter_button(client):
    page = _page(client)
    form, body = _catalog_filter_form(page)
    assert "絞り込む" not in body, (
        "フィルタの型では「絞り込む」ボタンは無く、条件変更で"
        f"その場で差し替えるはずですが、ボタンが残っています: {form}"
    )
    # ボタンは「フィルタをクリア」（#910）だけを置く。
    assert body.count("<button") == 1, (
        f"#catalog-filter-form 内のボタンはクリアだけのはずです: {form}"
    )
    assert 'id="catalog-filter-clear"' in body, body
    assert "フィルタをクリア" in body, body
    assert 'type="submit"' not in form, (
        f"#catalog-filter-form に submit が残っています: {form}"
    )
    # 検索入力そのものはフィルタ内に残る。
    assert 'id="catalog-q"' in body, body


def test_catalog_filter_input_wires_partial_update_on_change(client):
    page = _page(client)
    # #catalog-q への change、またはデバウンス付き input の配線を探す。
    # 配線先は既存の行差し替え関数 refreshCatalogRows であること
    # （その関数が /component-catalog/rows を fetch して tbody と
    # 件数表示を差し替えることは既存テストと同関数で担保する）。
    # ハンドラの書き方は問わない: インライン、関数参照、
    # refreshCatalogRows の直接登録のいずれでも、登録箇所の周辺
    # （または参照先の定義）をたどって最終的に refreshCatalogRows
    # に繋がることを確認する。
    m = re.search(
        r"(?:catalogQ|document\.getElementById\('catalog-q'\))"
        r"\.addEventListener\(\s*'(change|input)'",
        page,
    )
    assert m, (
        "#catalog-q に change／input イベントで部分更新する配線が"
        "ありません（現行は「絞り込む」ボタンの submit 経由だけです）"
    )
    event = m.group(1)
    window = page[m.start():m.start() + 1000]
    resolved = window
    if "refreshCatalogRows" not in resolved:
        ident = re.search(r",\s*([A-Za-z_$][\w$]*)\s*\)", window)
        if ident:
            name = re.escape(ident.group(1))
            definition = re.search(
                rf"(?:function\s+{name}\s*\([^)]*\)|{name}\s*=\s*"
                rf"(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>)\s*\{{(.+?)\n\s*\}}",
                page, re.S,
            )
            if definition:
                resolved = definition.group(1)
    if event == "input":
        # input の場合はキー入力ごとの過剰なリクエストにならない
        # 形（デバウンス）であること: タイマの解除と張り直しがあり、
        # 遅延実行の中（またはその先）で refreshCatalogRows を呼ぶ。
        assert "clearTimeout" in page and "setTimeout" in page, (
            "input イベントで発火する場合はデバウンス"
            "（clearTimeout＋setTimeout）が必要です"
        )
        assert "setTimeout" in resolved, (
            "#catalog-q の input ハンドラにデバウンスの "
            f"setTimeout がありません: {window[:200]}"
        )
    assert "refreshCatalogRows" in resolved or "setTimeout" in resolved, (
        f"#catalog-q の {event} ハンドラが行の差し替え"
        f"（refreshCatalogRows）に繋がっていません: {window[:200]}"
    )
    # 差し替え先は従来どおりサーバ側の /component-catalog/rows。
    assert ROWS_PATH in page


def test_catalog_filter_enter_does_not_reload_page(client):
    # 回帰ガード（現行でも submit の preventDefault で満たす）:
    # フォーム自体を無くす形でも、submit を preventDefault で
    # 止める形でもよいが、Enter でページ全体が再読み込みされる
    # 素の submit 経路を残さないこと。ブラウザでの実挙動は
    # tests_e2e/test_component_catalog_271.py が担う。
    page = _page(client)
    if 'id="catalog-filter-form"' not in page:
        return
    m = re.search(
        r"catalog-filter-form'?\)?\.addEventListener\(\s*'submit'"
        r"\s*,\s*\(?\s*\w*\)?\s*=>\s*\{?\s*e\.preventDefault\(\)",
        page,
    )
    assert m, (
        "#catalog-filter-form が残る場合は、submit を "
        "preventDefault で止める配線が必要です"
        "（Enter キーで再読み込みされます）"
    )
# ------------------------------------------------- 部品見本の作り直し
# 見本ページの節立て・並び・名称を DESIGN.md 第6節「部品目録」に
# 一致させる作り直しの期待する振る舞い。仕様の正は DESIGN.md
# 第6節と docs/screens/component-catalog.md。要点:
# - カラー（第2節）とタイポグラフィ（第3節）の節は冒頭に残る。
# - 続く節は目録の50項目の順序・名称どおりに並ぶ
#   （Issue #425 で折りたたみ、Issue #745 で行の並び替え操作、
#   Issue #788 でインラインエラーが増えた）。
# - タイポグラフィはインラインの font-size 直書きではなく実物の
#   部品・クラスで描く（#295 決定36）。
# - スイッチの見本は表の行の形で置き、配置（.switch-cell で
#   右寄せ・右端14px）まで再現する（#295 決定37）。
# - カラム表示切り替えの見本表は「表の仕様（クラス）」の節の中に
#   置く（独立節にしない）。
# - 銘柄コードの入力の見本は、実 API を叩かず見本専用の固定データ
#   で、引けるコード→銘柄名表示＋確定ボタン有効、引けないコード
#   →確定ボタン無効、の振る舞いを再現する。
# - 既存の配線・構造は維持する（.fcount と .tblwrap の隣接、
#   data-sort-mode="server"、/component-catalog/rows の部分更新、
#   #catalog-q の change 発火、#catalog-show-dialog、
#   #catalog-policy-checks と buildPolicyChecks、フォーム用
#   ダイアログの確定・取消ボタン。既存テストが引き続き担う）。

EXPECTED_CATALOG_H2 = [
    "カラー",
    "タイポグラフィ",
    "ヘッダ",
    "サイドナビ",
    "KPI カード",
    "表の仕様（クラス）",
    "表",
    "ツールバー行",
    "フィルタ",
    "操作要素の高さ",
    "ボタン",
    "行の並び替え操作（↑／↓）",
    "入力欄",
    "メモ入力欄",
    "スイッチ",
    "チェックボックス",
    "ラジオボタン・チェックボックスのラベル",
    "方針チェックボックス",
    "タグ",
    "タブ",
    "ダイアログ",
    "削除・取消",
    "結果表示",
    "トースト",
    "処理中表示",
    "実行中表示",
    "フォーム用ダイアログ",
    "折りたたみ",
    "ツールチップ",
    "追加フォーム",
    "大きめ入力欄",
    "フォームのヒント",
    "インラインエラー",
    "銘柄コードの入力",
    "注記",
    "アラート",
    "見出し",
    "節のインデント",
    "空状態",
    "進捗表示",
    "ボタンの無効化",
    "リンク",
    "項目・値表",
    "分類節と項目行",
    "即時保存フォーム",
    "主アクション行",
    "行操作セル",
    "選択肢グループ",
    "実行操作行",
    "グラフ",
    "AI回答本文",
    "生テキスト表示",
    "状態・符号表示",
]


def _h2_texts(page):
    return [
        " ".join(re.sub(r"<[^>]+>", " ", m).split())
        for m in re.findall(r"<h2[^>]*>(.*?)</h2>", page, re.S)
    ]


def test_catalog_h2_headings_match_design_catalog_order(client):
    # 節見出し（h2）が、カラー／タイポグラフィの後に目録51項目の
    # 順序・名称どおりに並ぶこと。現行は「入力欄・スイッチ・
    # チェックボックス・方針チェックボックス」の合体節や
    # 「フィルタと表」「カラム表示切り替え」の独立節があり、
    # 目録と一致しないため失敗する。
    page = _page(client)
    assert _h2_texts(page) == EXPECTED_CATALOG_H2, _h2_texts(page)


def test_catalog_typography_section_avoids_inline_font_size(client):
    # #295 決定36: タイポグラフィの見本は実物の部品・クラスで描き、
    # インラインの font-size 直書きをしない。現行は
    # style="font-size:23px" 等の直書きのため失敗する。
    page = _page(client)
    section = _section_by_heading(page, "タイポグラフィ")
    assert section, "タイポグラフィの節がありません"
    assert not re.search(r'style="[^"]*font-size', section), (
        "タイポグラフィの節に font-size のインライン直書きがあります"
    )


def test_catalog_switch_sample_is_table_row_with_switch_cell(client):
    # #295 決定37: スイッチの見本は表の行の形で置き、配置
    # （.switch-cell で右寄せ・右端14px）まで再現する。現行は
    # フォームのラベル内に span.switch-cell で置く形のため失敗する。
    page = _page(client)
    section = _section_by_heading(page, "スイッチ")
    assert section, "スイッチの専用の節がありません"
    m = re.search(
        r"<tr\b[^>]*>.*?<td[^>]*class=\"[^\"]*\bswitch-cell\b[^\"]*\""
        r"[^>]*>.*?</td>\s*</tr>",
        section, re.S,
    )
    assert m, "スイッチの見本が表の行（tr 内の td.switch-cell）にありません"
    assert re.search(
        r'<input[^>]*class="[^"]*\bswitch\b', m.group(0)
    ), "td.switch-cell の中に input.switch がありません"


def test_catalog_memo_textarea_sample_has_10_rows(client):
    # メモ入力欄（DESIGN.md 第6節）: 初期表示は10行の textarea。
    # 現行ページにメモ入力欄の節は無いため失敗する。
    page = _page(client)
    section = _section_by_heading(page, "メモ入力欄")
    assert section, "メモ入力欄の専用の節がありません"
    assert _spec_label(section), (
        "メモ入力欄の節に用途・パラメータのラベルがありません"
    )
    assert re.search(r'<textarea[^>]*rows="10"', section), (
        "メモ入力欄の見本（rows=\"10\" の textarea）がありません"
    )


def test_catalog_radio_sample_in_label_section(client):
    # ラジオボタン・チェックボックスのラベル（DESIGN.md 第6節）:
    # コントロールを左、文言を右に置く横並び。現行ページに
    # ラジオボタンの見本は無いため失敗する。
    page = _page(client)
    section = _section_by_heading(page, "ラジオボタン")
    assert section, "ラジオボタン・チェックボックスのラベルの節がありません"
    assert re.search(r'<input[^>]*type="radio"', section), (
        "ラジオボタンの見本がありません"
    )
    assert re.search(r'<input[^>]*type="checkbox"', section), (
        "ラベルの節にチェックボックスの見本がありません"
    )


def test_catalog_form_hint_section_has_hint_sample(client):
    # フォームのヒント（DESIGN.md 第6節）: 入力欄の下に置く短い
    # 説明文。実画面の型は .addform .hint（13px・ink-sub）。
    # 現行ページにこの節は無いため失敗する。
    page = _page(client)
    section = _section_by_heading(page, "フォームのヒント")
    assert section, "フォームのヒントの専用の節がありません"
    assert _spec_label(section), (
        "フォームのヒントの節に用途・パラメータのラベルがありません"
    )
    assert re.search(r'class="[^"]*\bhint\b', section), (
        "フォームのヒントの実物（.hint）がありません"
    )
    assert re.search(r'<input[^>]*type="text"', section), (
        "ヒントを付ける入力欄の見本がありません"
    )


def test_catalog_heading_section_shows_heading_levels(client):
    # 見出し（DESIGN.md 第6節）: ページ見出しは h1、節は h2、
    # 小節は h3。見本の節の中に小節（h3）の実物が現れること。
    # _section_by_heading はキーワードを含む最初の見出しで区切るため、
    # タイポグラフィ節の h3「見出しの見本（h3）」に先に一致してしまい
    # 「見出し」節の h3 を検証できない。ここでは h2 の完全一致で
    # 「見出し」節（次の h2 まで）を区切り、その範囲内の h3 を見る。
    page = _page(client)
    section = _section_by_exact_h2(page, "見出し")
    assert section, "見出しの専用の節がありません"
    assert "<h3" in section, "見出しの節に h3（小節）の見本がありません"


def test_catalog_link_section_uses_code_link_macro(client):
    # リンク（DESIGN.md 第6節）: 銘柄コードの外部リンクは
    # code_link マクロの描画（Yahoo リンク＋rel）で出す。
    # 現行はリンクの節が無く、code_link は行フラグメント側にしか
    # 出ないため失敗する。
    page = _page(client)
    section = _section_by_heading(page, "リンク")
    assert section, "リンクの専用の節がありません"
    assert YAHOO_LINK_RE.search(section), (
        "リンクの節に code_link マクロの描画がありません"
    )


def test_catalog_disabled_button_section_has_disabled_button(client):
    # ボタンの無効化（DESIGN.md 第6節）: 見た目は button:disabled
    # の共通ルールで付け、画面側でインラインに書かない。
    # 現行は無効化したボタンが進捗表示の節にあるだけで、専用の
    # 節が無いため失敗する。
    page = _page(client)
    section = _section_by_heading(page, "ボタンの無効化")
    assert section, "ボタンの無効化の専用の節がありません"
    m = re.search(r"<button\b[^>]*>", section)
    assert m, "ボタンの無効化の節に見本のボタンがありません"
    assert "disabled" in m.group(0), (
        "見本のボタンが disabled になっていません"
    )
    assert "style=" not in m.group(0), (
        "無効化の見た目をインライン style で書いています"
    )


def test_catalog_column_toggle_table_inside_table_spec_section(client):
    # カラム表示切り替えの見本表は「表の仕様（クラス）」の節の
    # 中に置く（独立節にしない）。現行は独立節のため、表の仕様の
    # 節自体が無く失敗する。独立節が残っていないことは
    # test_catalog_h2_headings_match_design_catalog_order が担う。
    page = _page(client)
    section = _section_by_heading(page, "表の仕様")
    assert section, "表の仕様（クラス）の節がありません"
    assert "data-column-toggle" in section, (
        "カラム表示切り替えの見本表（data-column-toggle）が"
        "表の仕様（クラス）の節の範囲内にありません"
    )
    assert "data-column-fixed" in section, (
        "識別列の固定（data-column-fixed）が節の範囲内にありません"
    )


def _code_input_section(page):
    section = _section_by_heading(page, "銘柄コードの入力")
    assert section, "銘柄コードの入力の専用の節がありません"
    return section


def test_catalog_code_input_section_has_controls(client):
    # 銘柄コードの入力（DESIGN.md 第6節）: コード入力欄・銘柄名の
    # 表示先・確定ボタンが節内に揃うこと。確定ボタンは初期状態
    # （コード未入力＝引けない状態）では無効であること。無効化を
    # ページ側スクリプトで付ける実装の場合は、その配線でもよい。
    # 現行ページにこの節は無いため失敗する。
    page = _page(client)
    section = _code_input_section(page)
    assert re.search(r'<input[^>]*type="text"', section), (
        "銘柄コードの入力欄がありません"
    )
    assert re.search(
        r'(?:id|class)="[^"]*(?:name|preview)', section
    ), "銘柄名の表示先（name／preview の要素）がありません"
    buttons = _section_buttons(section)
    assert buttons, "銘柄コードの節に確定ボタンがありません"
    element_id, _label, attrs = buttons[-1]
    if "disabled" not in attrs:
        chunk = _wiring_chunk(page, element_id) if element_id else ""
        assert ".disabled" in chunk, (
            "確定ボタンが初期状態で無効になっておらず、無効化の"
            f"配線もありません: {buttons}"
        )


def test_catalog_code_input_sample_data_pairs_code_and_name(client):
    # 引けるコードの具体値は仕様で固定されていないため、見本
    # ページ自身が提示する対応（節内の案内、またはページ内の
    # スクリプトに見本データとして現れるコードと名前の対応）から
    # 「コード→銘柄名」の提示があることを確認する形にする。
    # 現行ページにこの節は無いため失敗する。
    page = _page(client)
    section = _code_input_section(page)
    text = _plain_text(section)
    codes = re.findall(r"(?<!\d)(\d{4}[A-Z]?)(?!\d)", text)
    assert codes, "銘柄コードの節に引けるコードの提示がありません"
    paired = False
    for code in codes:
        idx = text.find(code)
        after = text[idx + len(code):idx + len(code) + 40]
        if re.search(r"[\u3040-\u30ff\u4e00-\u9fff]{2,}", after):
            paired = True
            break
        # 節内ではなくページ内のスクリプトの見本データで
        # コードと名前が対応付けて提示されている形でもよい。
        script_at = page.rfind(code, 0, page.rfind("<script"))
        if script_at == -1:
            script_at = page.find(code, page.rfind("<script"))
        if script_at != -1:
            near = page[script_at:script_at + 120]
            if re.search(r"[\u3040-\u30ff\u4e00-\u9fff]{2,}", near):
                paired = True
                break
    assert paired, (
        "見本データのコードと銘柄名の対応がページ内に提示されて"
        f"いません: codes={codes}"
    )
