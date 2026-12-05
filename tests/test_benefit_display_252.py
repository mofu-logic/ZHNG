"""Issue #252「#114の表示と優待ステータスの入口を手直しする」の仕様テスト。

仕様の正典は Issue #252（2026-12-04 ろじさん決定）。要点:

1. 配当・優待マスタ（/master）のフィルタは保有株一覧と同じ
   即時絞り込みにする。条件の定義は（配当あり＝
   dividend_forecast>0、優待あり＝benefit_status が「あり」、
   保有中のみ＝holdings に行がある）。当初（#252）はクライアント
   側の出し分けだったが、#262 単位Eでサーバ側（DB）絞り込み＋
   部分更新（GET /master/rows）へ移行した。ページ本体（/master）
   はパラメタが付いていても常に全行を返し、画面には件数表示が
   ある。サーバ側の移行は
   tests/test_master_server_filter_sort_262.py で担保する。
2. マスタ／購入候補（/candidates）の表に「優待」カラムを新設し、
   設定値（未設定／なし／あり／廃止）を表示する。銘柄名セルに
   ステータス文字列も値も入れない。画面のどこにも（入力ラベル・
   ヒント・ヘルプ文を含む）「優待ステータス」という語を出さない。
   「廃止」の行はグレー寄り表示＋「廃止」タグで示す。
   DESIGN.md 第12節では、利用者向けの名称が「優待」で
   「優待ステータス」は内部名である形に書き換える。
3. 優待メモ（/benefit-memos）では、対応の状態（handling_status）の
   セルに優待の値を結合表示しない。優待の値は独立した「優待」
   カラムで表示する（表示のみ）。編集ダイアログから優待の
   変更欄を外す。
4. 買いの追加（POST /api/v1/buys）と実績に合わせる（align）の
   入口整理は test_benefit_status_114_pr2.py 側の書き換えで担保する
   （本ファイルではダイアログの静的 HTML を確認する）。
5. 各ページの説明文（hint、data-tip 等）が新しい振る舞いと
   食い違わないこと（「変えた場合だけ反映されます」が残って
   いないこと、「優待ステータス」が説明文に残っていないこと）。
"""
import re
from pathlib import Path

import pytest
from conftest import seed_stock_holding

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_MD = REPO_ROOT / "DESIGN.md"

GRAY_MARKERS = ("gray", "grey", "muted", "グレー")


# ------------------------------------------------------------ seed 補助


def _seed_master(db, code, name, status=None, dividend=40, held=False):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        (code, name),
    )
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES (%s, %s, %s)"
        " ON CONFLICT(code) DO NOTHING",
        (code, dividend, dividend),
    )
    if held:
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, '特定', 800, 100)",
            (code,),
        )
    if status is not None:
        db.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES (%s, %s, 5000)",
            (code, status),
        )
    db.commit()


def _seed_filter_matrix(db):
    # code, held, dividend, benefit_status（None は benefits 行なし）
    matrix = [
        ("3001", True, 40, "あり"),
        ("3002", True, 0, "なし"),
        ("3003", False, 40, "あり"),
        ("3004", True, 40, "なし"),
        ("3005", False, 0, None),
    ]
    for code, held, dividend, status in matrix:
        _seed_master(db, code, f"銘柄{code}", status=status,
                     dividend=dividend, held=held)
    return {code for code, *_ in matrix}


def _seed_candidate(db, code, status=None):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, '候補銘柄', '東証') ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    if status is not None:
        db.execute(
            "INSERT INTO benefits(code, benefit_status)"
            " VALUES (%s, %s)",
            (code, status),
        )
    db.commit()


# ------------------------------------------------------------ HTML 補助


def _page_codes(page):
    return set(re.findall(r"finance\.yahoo\.co\.jp/quote/(\d+)", page))


def _rows(page, table_id):
    """指定テーブルの各行を (trタグ, セル文字列リスト) で返す。"""
    m = re.search(
        rf'<table id="{table_id}"[^>]*>(.*?)</table>', page, re.S)
    assert m, f"表 #{table_id} が画面にありません"
    out = []
    for tr_tag, body in re.findall(r"(<tr[^>]*>)(.*?)</tr>", m.group(1), re.S):
        cells = []
        for cell in re.findall(r"<td[^>]*>(.*?)</td>", body, re.S):
            text = re.sub(r"<[^>]+>", " ", cell)
            cells.append(re.sub(r"\s+", " ", text).strip())
        out.append((tr_tag, body, cells))
    return out


def _headers(page, table_id):
    m = re.search(
        rf'<table id="{table_id}"[^>]*>(.*?)</table>', page, re.S)
    assert m, f"表 #{table_id} が画面にありません"
    head = re.search(r"<thead>(.*?)</thead>", m.group(1), re.S)
    assert head, f"表 #{table_id} に thead がありません"
    return [
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).strip()
        for h in re.findall(r"<th[^>]*>(.*?)</th>", head.group(1), re.S)
    ]


def _row_for(page, table_id, code):
    for tr_tag, body, cells in _rows(page, table_id):
        if code in body:
            return tr_tag, body, cells
    raise AssertionError(f"銘柄 {code} の行が #{table_id} にありません")


def _has_gray_marker(text):
    lowered = text.lower()
    return any(m in lowered or m in text for m in GRAY_MARKERS)


# ------------------------------------------ 1. /master は常に全行を返す


@pytest.mark.parametrize("query", [
    "dividend_only=1",
    "benefit_only=1",
    "held_only=1",
    "dividend_only=1&held_only=1",
    "benefit_only=1&held_only=1",
    "dividend_only=1&benefit_only=1&held_only=1",
])
def test_master_ignores_server_filter_params(client, db, query):
    # ページ本体は旧クエリパラメタでは絞り込まない: パラメタが
    # 付いていても全行が返る（絞り込みは /master/rows で行う）。
    codes = _seed_filter_matrix(db)
    page = client.get(f"/master?{query}").text
    assert _page_codes(page) == codes


def test_master_unfiltered_returns_all_rows(client, db):
    codes = _seed_filter_matrix(db)
    page = client.get("/master").text
    assert _page_codes(page) == codes


def test_master_filter_is_server_side_structure(client, db):
    _seed_filter_matrix(db)
    page = client.get("/master").text
    # フィルタのチェックボックス自体は残る。
    for label in ("配当あり", "優待あり", "保有中のみ"):
        assert label in page, f"フィルタ「{label}」がありません"
    # サーバへ再送信する絞り込みフォームではない（再読み込みで
    # 絞る形ではない）。
    assert '<form method="get" action="/master"' not in page
    assert "絞り込む" not in page
    # 件数表示は標準文言で、表のツールバー行の左端に置く前提の場所
    # （フィルタ行の外）にある。
    assert "fcount" in page
    assert "データ数：5件" in page
    # 絞り込みはサーバ側（/master/rows）で行い、行にクライアント側
    # 判定用の data 属性は埋め込まない。
    assert "/master/rows" in page
    for code in ("3001", "3002", "3003", "3004", "3005"):
        tr_tag, _body, _cells = _row_for(page, "master", code)
        assert "data-dividend" not in tr_tag, tr_tag
        assert "data-held" not in tr_tag, tr_tag


# ------------------------------------------ 2. 「優待」カラムと文言


def test_master_page_has_benefit_column(client, db):
    _seed_master(db, code="1001", name="銘柄1001", status="あり")
    _seed_master(db, code="1002", name="銘柄1002", status="なし")
    _seed_master(db, code="1003", name="銘柄1003", status=None)
    _seed_master(db, code="1004", name="銘柄1004", status="廃止")
    page = client.get("/master").text
    headers = _headers(page, "master")
    assert "優待" in headers, f"「優待」カラムがありません: {headers}"
    col = headers.index("優待")
    name_col = headers.index("銘柄名")
    expected = {"1001": "あり", "1002": "なし",
                "1003": "未設定", "1004": "廃止"}
    for code, status in expected.items():
        _tag, _body, cells = _row_for(page, "master", code)
        # 優待カラムに設定値が出る。
        assert status in cells[col], (code, cells)
        if status != "廃止":
            assert cells[col] == status, (code, cells)
        # 銘柄名セルにステータス文字列も値も入れない。
        assert status not in cells[name_col], (code, cells)
        assert "優待" not in cells[name_col], (code, cells)


def test_master_page_haishi_row_gray_and_tag_in_benefit_column(client, db):
    _seed_master(db, code="1001", name="銘柄1001", status="あり")
    _seed_master(db, code="1002", name="銘柄1002", status="廃止")
    page = client.get("/master").text
    headers = _headers(page, "master")
    col = headers.index("優待")
    _tag, body, cells = _row_for(page, "master", "1002")
    assert "廃止" in cells[col]
    assert '<span class="tag">廃止</span>' in body
    assert _has_gray_marker(body)
    _t2, body1, _c1 = _row_for(page, "master", "1001")
    assert "廃止" not in body1


def test_candidates_page_has_benefit_column(client, db):
    _seed_candidate(db, code="7777", status="廃止")
    _seed_candidate(db, code="7778", status="あり")
    _seed_candidate(db, code="7779", status=None)
    page = client.get("/candidates").text
    headers = _headers(page, "candidates")
    assert "優待" in headers, f"「優待」カラムがありません: {headers}"
    col = headers.index("優待")
    name_col = headers.index("銘柄名")
    expected = {"7777": "廃止", "7778": "あり", "7779": "未設定"}
    for code, status in expected.items():
        _tag, _body, cells = _row_for(page, "candidates", code)
        assert status in cells[col], (code, cells)
        assert status not in cells[name_col], (code, cells)
        assert "優待" not in cells[name_col], (code, cells)


def test_candidates_page_haishi_row_gray_and_tag(client, db):
    _seed_candidate(db, code="7777", status="廃止")
    _seed_candidate(db, code="7778", status="あり")
    page = client.get("/candidates").text
    _tag, body, _cells = _row_for(page, "candidates", "7777")
    assert '<span class="tag">廃止</span>' in body
    assert _has_gray_marker(body)
    _t2, body1, _c1 = _row_for(page, "candidates", "7778")
    assert "廃止" not in body1


@pytest.mark.parametrize("path", [
    "/master", "/candidates", "/benefit-memos", "/history", "/",
])
def test_no_benefit_status_word_on_pages(client, db, path):
    # 「優待ステータス」は内部名: 入力ラベル・ヒント・ヘルプ文を
    # 含め、画面のどこにも出さない。
    seed_stock_holding(db, code="1001", name="銘柄1001", benefit=5000)
    _seed_candidate(db, code="7777", status="あり")
    _seed_master(db, code="1002", name="マスタ銘柄", status="あり")
    page = client.get(path).text
    assert "優待ステータス" not in page, f"{path} に「優待ステータス」が残っています"


def test_no_changed_only_wording_on_pages(client, db):
    # 「変えた場合だけ反映」という旧仕様の説明文が残っていない。
    seed_stock_holding(db, code="1001", name="銘柄1001", benefit=5000)
    for path in ("/history", "/"):
        page = client.get(path).text
        assert "変えた場合だけ" not in page, path
        assert "変更しない" not in page, path


def test_design_md_benefit_term_is_user_facing_yuutai():
    text = DESIGN_MD.read_text(encoding="utf-8")
    m = re.search(r"## 12\..*?(?=\n## |\Z)", text, re.S)
    assert m, "DESIGN.md 第12節がありません"
    sec = m.group(0)
    # 利用者向けの名称は「優待」で、「優待ステータス」は内部名
    # である形に書き換えられている。
    assert re.search(r"「優待」は", sec), sec
    assert "内部名" in sec and "優待ステータス" in sec, sec
    # 旧定義（画面では「優待ステータス」という名称を使う）は残らない。
    assert "画面ではこの名称を使" not in sec, sec


# ------------------------------------------ 3. 優待メモ


def _seed_memo(db, code="1001", status="あり", handling="カタログ選び"):
    seed_stock_holding(db, code=code, name=f"銘柄{code}", benefit=5000)
    if status != "あり":
        db.execute(
            "UPDATE benefits SET benefit_status=%s WHERE code=%s",
            (status, code),
        )
        db.commit()


def test_benefit_memos_status_cell_not_combined(client, db):
    _seed_memo(db, code="1001", status="あり")
    r = client.put(
        "/api/v1/benefit-memos/1001", json={"status": "カタログ選び"})
    assert r.status_code == 200
    page = client.get("/benefit-memos").text
    headers = _headers(page, "benefit-memos")
    assert "優待" in headers, f"「優待」カラムがありません: {headers}"
    benefit_col = headers.index("優待")
    status_col = headers.index("ステータス")
    _tag, _body, cells = _row_for(page, "benefit-memos", "1001")
    # 対応の状態のセルは handling_status の値だけ（優待の値を
    # 結合表示しない）。
    assert cells[status_col] == "カタログ選び", cells
    # 優待の値は独立した「優待」カラムに出る。
    assert cells[benefit_col] == "あり", cells


def test_benefit_memos_haishi_row_benefit_column(client, db):
    _seed_memo(db, code="1002", status="廃止")
    page = client.get("/benefit-memos").text
    headers = _headers(page, "benefit-memos")
    benefit_col = headers.index("優待")
    status_col = headers.index("ステータス")
    _tag, body, cells = _row_for(page, "benefit-memos", "1002")
    assert "廃止" in cells[benefit_col], cells
    assert '<span class="tag">廃止</span>' in body
    assert _has_gray_marker(body)
    # ステータス（対応の状態）セル側には優待の値を結合しない。
    assert "廃止" not in cells[status_col], cells


def test_benefit_memos_editor_has_no_benefit_status_field(client, db):
    _seed_memo(db, code="1001", status="あり")
    page = client.get("/benefit-memos").text
    # 編集ダイアログから優待の変更欄を外す: ダイアログ生成
    # スクリプトにステータスの選択欄が無く、マスタ編集 API への
    # 送信も行わない（変更はマスタ側に一本化）。
    assert "benefitStatusSelect" not in page
    assert "dividend-benefits" not in page
    assert "優待ステータス" not in page


# ------------------------------------------ 4. ダイアログの選択肢（静的 HTML）


def _dialog_segment(page, start_marker, end_marker):
    assert start_marker in page, f"{start_marker} がありません"
    seg = page.split(start_marker)[1]
    if end_marker is not None:
        seg = seg.split(end_marker)[0]
    return seg


def _benefit_select_options(segment):
    m = re.search(
        r'<select name="benefit_status">(.*?)</select>', segment, re.S)
    assert m, "benefit_status の選択欄がありません"
    options = []
    for attrs, label in re.findall(
            r"<option([^>]*)>(.*?)</option>", m.group(1), re.S):
        value = re.search(r'value="([^"]*)"', attrs)
        options.append((value.group(1) if value else label.strip(),
                        label.strip()))
    return options


@pytest.mark.parametrize("page_path,start,end", [
    ("/history", 'id="buy-add-overlay"', 'id="sell-add-overlay"'),
    ("/", 'id="holding-align-overlay"', 'id="holding-import-overlay"'),
])
def test_entry_dialogs_options_have_no_unchanged(
        client, db, page_path, start, end):
    # 「変更しない」を廃止する。選択肢は「あり」「なし」を基本とし、
    # 「廃止」は現在のステータスが「廃止」の銘柄で初期表示を再現
    # するために残してよいが、「未設定」「変更しない」は置かない。
    seed_stock_holding(db, code="1001", name="銘柄1001", benefit=5000)
    page = client.get(page_path).text
    seg = _dialog_segment(page, start, end)
    assert "変更しない" not in seg
    assert "優待ステータス" not in seg
    assert "変えた場合だけ" not in seg
    options = _benefit_select_options(seg)
    values = {v for v, _label in options} | {label for _v, label in options}
    assert "あり" in values and "なし" in values, options
    assert "未設定" not in values, options
    assert "" not in {v for v, _label in options}, options
