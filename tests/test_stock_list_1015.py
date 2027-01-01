"""Issue #1015: 保有銘柄一覧と購入候補を「銘柄一覧」に統合する。

合意済み仕様（テストで固定する要所）:

- メニューは「銘柄一覧」1項目。表示モードは保有／優待／購入候補／
  すべての順でタブ表示し、URL は /stocks/holdings（保有・初期）、
  /stocks/benefits（優待）、/stocks/candidates（購入候補）、
  /stocks/all（すべて）。トップ / は /stocks/holdings へ、旧
  /candidates は /stocks/candidates へリダイレクト（クエリ保持）。
- 保有モード＝既存保有銘柄一覧の通常モード（KPI・投資信託表・
  保有銘柄の追加／インポート含む）。購入候補モード＝既存購入候補の
  通常モード（候補登録フォーム含む、KPI／投資信託なし）。
- 優待モードの母集団は保有かつ優待あり（benefit_status='あり'）
  のみ。候補のみ・優待なし／未設定／廃止の保有・優待だけの銘柄は
  出ない。列は既存の保有側優待モード列組。KPI・投資信託・
  主アクションなし。集約は入れないため、口座×証券会社で複数行
  ある保有は優待モードでも行のまま出る（既存の優待モードと同じ）。
- すべてモードは保有行（口座×証券会社ごと）＋候補のみ行を1表に
  出す。保有かつ候補は保有行だけ（重複なし）で希望購入価格・
  優先度も表示する。列は保有通常列ベースで、現在値の直後に
  希望購入価格・優先度。該当しない列は「―」。KPI・投資信託・
  保有追加／インポート・候補登録を表示する。
- フィルタ・列表示・並べ替えはモードごとに保持する（Cookie の
  表 id をモード別に分ける。既存の holdings／candidates の保存値は
  保有／購入候補モードへ引き継ぐ）。フィルタをクリアは現モード分
  だけ（クリアの実操作は tests_e2e/test_stock_list_1015.py）。
- CSV は全モード搭載（/stocks/<mode>/export.csv）。フィルタ適用後
  の行で、カラムは表示列の品ぞろえ（操作列除く、表示していない列
  は含めない。候補 CSV の旧・表外列の1株配当／配当予想の開示日は
  含めない）。表示列の指定は columns クエリ（カンマ区切りキー）で
  受け、未指定時はモードの初期表示列。

仕様に無い点は発明せず、次の点はテスト側の契約として固定する
（テスト作成担当から実装担当への申し送り）:

- メニューの「銘柄一覧」と各タブは、それぞれのモード URL への
  リンクとし、現在のモードのタブには active クラスか
  aria-current のどちらかで現在位置を示す。
- 保有／購入候補モードの表 id は既存どおり holdings／candidates
  とし、既存 Cookie（filter_／sort_ の表 id、列表示の
  columns_holdings_normal／columns_candidates_normal）がそのまま
  効く。優待／すべての表 id の名前自体は固定せず、描画された表の
  id から filter_<表id>／sort_<表id> を組み立てて、モード別に
  保持されることだけを固定する（保有／購入候補とは別 id で、
  優待とすべても互いに別 id であること）。
- 優待／すべてのフィルタは保有側の条件（q・benefit_status・
  account 等）を使う。すべてモードで口座を指定したら、口座の
  無い候補のみ行は条件に合わないものとして出ない。
- columns クエリのキーは既存の列キー（data-column-key）を使う。
  すべてモードの希望購入価格・優先度は購入候補側の既存キー
  target_price／priority とする。columns に操作列（ops）を
  含めても CSV には出さない。
- すべてモードの操作列の有無は仕様に無いため、末尾に「操作」が
  あってもよいことにする（他の列の並びは固定する）。
- CSV の該当なしセルは画面どおり「―」でも空欄でもよい（画面の
  「―」は固定する）。CSV のファイル名・文字コード等の細部は
  既存の候補 CSV の流儀（BOM 付き UTF-8）に合わせ、ここでは
  BOM と text/csv だけを確認する。

Red の見込み（実装前の現行コード）: /stocks/* は無く 404、/ は
保有銘柄一覧をそのまま返し、メニューも旧2項目のため、各テストは
セットアップのエラーではなく仕様未達として失敗する。

実装担当への注意: モード URL（/stocks/holdings 等）は既存の銘柄
詳細 /stocks/{code} と競合するため、モード側を先に解決すること
（銘柄詳細が壊れないことは既存テスト側で担保される）。
"""
import csv
import io
import re
from collections import Counter
from urllib.parse import quote, urlencode

from bs4 import BeautifulSoup

MODES = ("holdings", "benefits", "candidates", "all")
MODE_LABELS = ["保有", "優待", "購入候補", "すべて"]
MODE_PATHS = [f"/stocks/{m}" for m in MODES]

HOLDING_LABELS = [
    "銘柄コード", "銘柄名", "口座", "証券会社", "現在値",
    "平均取得単価", "株数", "評価額", "損益額", "損益率",
    "取得利回り", "配当利回り", "年間配当予想", "優待",
    "優待体感額", "優待込み利回り", "方針", "判断日", "判断メモ",
    "売却候補",
]
BENEFIT_LABELS = [
    "銘柄コード", "銘柄名", "現在値", "配当利回り", "優待",
    "権利確定月", "優待内容", "優待体感額", "優待込み利回り",
    "優待更新日", "操作",
]
CANDIDATE_LABELS = [
    "銘柄コード", "銘柄名", "優待", "現在値", "前日比",
    "配当利回り", "PER（会社予想）", "PBR", "自己資本比率", "ROE",
    "方針", "優先度", "メモ", "希望購入価格", "判断更新日", "操作",
]
ALL_LABELS = (
    HOLDING_LABELS[:5] + ["希望購入価格", "優先度"]
    + HOLDING_LABELS[5:]
)
EXPECTED_LABELS = {
    "holdings": HOLDING_LABELS,
    "benefits": BENEFIT_LABELS,
    "candidates": CANDIDATE_LABELS,
    "all": ALL_LABELS,
}
# 母集団（銘柄コードの多重集合。並び順はモードごとの既定に任せる）。
EXPECTED_CODES = {
    # 1001 は口座×証券会社で2行。1007（優待だけ）は出ない。
    "holdings": ["1001", "1001", "1002", "1003", "1006", "1008"],
    # 保有かつ優待ありのみ（1001×2行・1008）。候補のみ 1004、
    # 優待なし 1002・未設定 1003・廃止 1006、優待だけ 1007 は出ない。
    "benefits": ["1001", "1001", "1008"],
    "candidates": ["1001", "1004", "1005"],
    # 保有行＋候補のみ行（1004・1005）。保有かつ候補の 1001 は
    # 保有行だけ。優待だけ 1007 は出ない。
    "all": ["1001", "1001", "1002", "1003", "1004", "1005",
            "1006", "1008"],
}


def _seed(db):
    """保有／候補／優待の重なりを一通り含む母集団を作る。

    1001 保有（2行）かつ候補かつ優待あり
    1002 保有・優待なし／1003 保有・優待未設定／1006 保有・優待廃止
    1008 保有・優待あり
    1004 候補のみ・優待あり／1005 候補のみ・優待なし
    1007 優待だけ（保有でも候補でもない）
    """
    db.execute("INSERT INTO brokers(name) VALUES ('証券A'), ('証券B')")
    stocks = [
        ("1001", "保有候補優待あり"), ("1002", "保有優待なし"),
        ("1003", "保有優待未設定"), ("1004", "候補のみ優待あり"),
        ("1005", "候補のみ優待なし"), ("1006", "保有優待廃止"),
        ("1007", "優待だけ銘柄"), ("1008", "保有優待あり二"),
    ]
    for code, name in stocks:
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')", (code, name))
    holdings = [
        ("1001", "特定", "証券A", 800, 100),
        ("1001", "NISA", "証券B", 900, 50),
        ("1002", "特定", "証券A", 1500, 100),
        ("1003", "普通", "証券B", 400, 10),
        ("1006", "特定", "証券A", 250, 100),
        ("1008", "特定", "証券A", 1000, 100),
    ]
    for code, account, broker, avg, shares in holdings:
        db.execute(
            "INSERT INTO holdings(code, account_type, broker,"
            " avg_price, shares) VALUES (%s, %s, %s, %s, %s)",
            (code, account, broker, avg, shares))
    benefits = [
        ("1001", "あり", 5000, "自社製品", [3, 9], "2026-01-10"),
        ("1002", "なし", None, None, [], None),
        ("1003", "未設定", None, None, [], None),
        ("1004", "あり", 3000, "食事優待券", [6], "2026-01-11"),
        ("1005", "なし", None, None, [], None),
        ("1006", "廃止", None, "旧優待", [12], "2025-12-01"),
        ("1007", "あり", 1000, "カタログ", [12], "2026-01-12"),
        ("1008", "あり", 2000, "カタログギフト", [12], "2026-01-13"),
    ]
    for code, status, value, desc, months, updated in benefits:
        db.execute(
            "INSERT INTO benefits(code, benefit_status,"
            " benefit_value, benefit_desc, benefit_record_months,"
            " benefit_updated_on) VALUES (%s, %s, %s, %s, %s, %s)",
            (code, status, value, desc, months, updated))
    candidates = [
        ("1001", "A", "2026-01-01 10:00:00+09"),
        ("1004", "B", "2026-01-02 10:00:00+09"),
        ("1005", "C", "2026-01-03 10:00:00+09"),
    ]
    for code, priority, added_at in candidates:
        db.execute(
            "INSERT INTO candidates(code, priority, added_at)"
            " VALUES (%s, %s, %s)", (code, priority, added_at))
    judgments = [
        ("1001", "配当", "判断メモ1001", 900),
        ("1004", "優待", "候補メモ1004", 1500),
        ("1005", "配当", "候補メモ1005", 650),
    ]
    for code, policy, memo, target in judgments:
        db.execute(
            "INSERT INTO stock_judgments(code, policy, memo,"
            " target_price, judgment_on, judgment_note,"
            " judgment_updated_on) VALUES (%s, %s, %s, %s,"
            " '2026-02-01', %s, '2026-02-01')",
            (code, policy, memo, target, memo))
    snapshots = [
        # code, close, prev, dividend
        ("1001", 1000, 980, 40), ("1002", 2000, 2000, 20),
        ("1003", 500, 500, None), ("1004", 1800, 1700, 54),
        ("1005", 700, 700, 0), ("1006", 300, 300, 0),
        ("1007", 999, 999, 10), ("1008", 1200, 1200, 30),
    ]
    for code, close, prev, dividend in snapshots:
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date,"
            " close_price, prev_close, dividend_forecast,"
            " dividend_disc_date, per, pbr, equity_ratio, roe)"
            " VALUES (%s, '2026-04-01', %s, %s, %s, '2026-03-31',"
            " 10, 1.0, 50, 8)", (code, close, prev, dividend))
    db.commit()


# ------------------------------------------------------------ 描画の読み取り

def _get(client, path, **params):
    r = client.get(path, params=params or None)
    assert r.status_code == 200, f"GET {path} -> {r.status_code}"
    return r.text


def _main_table(page):
    """銘柄一覧の主表（見出しに銘柄コードを持つ表）とその id。"""
    soup = BeautifulSoup(page, "html.parser")
    for table in soup.find_all("table"):
        labels = [th.get_text().strip()
                  for th in table.select("thead th")]
        if "銘柄コード" in labels:
            return soup, table
    raise AssertionError("銘柄コード列のある表がありません")


def _hidden_indexes(soup, table):
    """列表示スタイル等で隠れている列位置（0始まり）の集合。"""
    hidden = set()
    style = soup.find("style", id=f"{table.get('id')}-column-style")
    if style is not None:
        hidden |= {int(n) - 1 for n in re.findall(
            r"th:nth-child\((\d+)\)", style.get_text())}
    for idx, th in enumerate(table.select("thead th")):
        if th.has_attr("hidden") or "display:none" in (
                th.get("style") or "").replace(" ", ""):
            hidden.add(idx)
    return hidden


def _visible_labels(page):
    soup, table = _main_table(page)
    labels = [th.get_text().strip()
              for th in table.select("thead th")]
    hidden = _hidden_indexes(soup, table)
    return [label for idx, label in enumerate(labels)
            if idx not in hidden]


def _rows(page):
    """主表の行を {列見出し: セル文字列} のリストにする。"""
    _soup, table = _main_table(page)
    labels = [th.get_text().strip()
              for th in table.select("thead th")]
    rows = []
    for tr in table.select("tbody tr"):
        cells = [td.get_text(" ", strip=True)
                 for td in tr.find_all("td", recursive=False)]
        if len(cells) == len(labels):
            rows.append(dict(zip(labels, cells)))
    return rows


def _codes(page):
    return [row["銘柄コード"] for row in _rows(page)]


def _is_visible(element):
    """hidden 属性・display:none・閉じた dialog の中なら不可視。"""
    node = element
    while node is not None and getattr(node, "name", None):
        if node.has_attr("hidden"):
            return False
        if "display:none" in (node.get("style") or "").replace(" ", ""):
            return False
        if node.name == "dialog" and not node.has_attr("open"):
            return False
        node = node.parent
    return True


def _visible_action(page, text):
    """文言が一致する見えているボタン／リンクがあるか。"""
    soup = BeautifulSoup(page, "html.parser")
    return any(
        el.get_text(" ", strip=True) == text and _is_visible(el)
        for el in soup.find_all(["button", "a"]))


def _section_visible(page, element_id):
    soup = BeautifulSoup(page, "html.parser")
    el = soup.find(id=element_id)
    return el is not None and _is_visible(el)


def _kpi_visible(page):
    soup = BeautifulSoup(page, "html.parser")
    return any(_is_visible(el) for el in soup.select(".kpi"))


def _cookie(params):
    return quote(urlencode(params, doseq=True), safe="")


def _numbers(text):
    return [float(x) for x in re.findall(
        r"[-+]?\d+(?:\.\d+)?", (text or "").replace(",", ""))]


# ------------------------------------------------------------ URL・メニュー・タブ

def test_redirects_to_mode_urls(client, db):
    _seed(db)
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (301, 302, 303, 307, 308), r.status_code
    assert r.headers["location"] == "/stocks/holdings"
    r = client.get("/candidates", follow_redirects=False)
    assert r.status_code in (301, 302, 303, 307, 308), r.status_code
    assert r.headers["location"] == "/stocks/candidates"
    # 旧 URL のクエリは保持する。
    r = client.get("/candidates?priority=B&policy=%E5%84%AA%E5%BE%85",
                   follow_redirects=False)
    assert r.status_code in (301, 302, 303, 307, 308), r.status_code
    location = r.headers["location"]
    assert location.startswith("/stocks/candidates?"), location
    assert "priority=B" in location, location


def test_menu_has_single_stock_list_item(client, db):
    _seed(db)
    page = _get(client, "/stocks/holdings")
    soup = BeautifulSoup(page, "html.parser")
    sidebar = soup.find(id="sidebar")
    assert sidebar is not None
    links = [(a.get_text(" ", strip=True), a.get("href"))
             for a in sidebar.find_all("a")]
    labels = [label for label, _href in links]
    assert labels.count("銘柄一覧") == 1, labels
    assert "保有銘柄一覧" not in labels, labels
    assert "購入候補" not in labels, labels
    href = dict(links)["銘柄一覧"]
    assert href == "/stocks/holdings", href


def test_mode_tabs_order_links_and_current(client, db):
    _seed(db)
    for mode, label in zip(MODES, MODE_LABELS):
        page = _get(client, f"/stocks/{mode}")
        soup = BeautifulSoup(page, "html.parser")
        main = soup.find("main") or soup
        tabs = []
        for el in main.find_all(["a", "button"]):
            text = el.get_text(" ", strip=True)
            if text in MODE_LABELS:
                tabs.append((text, el))
        assert [text for text, _el in tabs] == MODE_LABELS, mode
        assert [el.get("href") for _text, el in tabs] == MODE_PATHS, \
            mode
        current = dict(tabs)[label]
        classes = current.get("class") or []
        assert "active" in classes or current.has_attr(
            "aria-current"), (mode, current)


# ------------------------------------------------------------ モードごとの画面

def test_each_mode_population_and_visible_columns(client, db):
    _seed(db)
    for mode in MODES:
        page = _get(client, f"/stocks/{mode}")
        assert Counter(_codes(page)) == Counter(
            EXPECTED_CODES[mode]), mode
        labels = _visible_labels(page)
        expected = EXPECTED_LABELS[mode]
        if mode == "all" and labels == expected + ["操作"]:
            labels = expected
        assert labels == expected, mode


def test_mode_sections_and_main_actions(client, db):
    _seed(db)
    pages = {mode: _get(client, f"/stocks/{mode}") for mode in MODES}
    # 保有: 投資信託・保有の追加／インポート。候補登録は無い。
    # KPIカードはサマリーへ移したため全モードで出ない（#1021）。
    assert not _kpi_visible(pages["holdings"])
    assert _section_visible(pages["holdings"],
                            "investment-trusts-section")
    assert _visible_action(pages["holdings"], "保有銘柄の追加")
    assert _visible_action(pages["holdings"], "保有銘柄のインポート")
    assert not _visible_action(pages["holdings"], "候補に登録")
    # 購入候補: 候補登録フォーム。KPI・投資信託・保有の主操作は無い。
    assert _visible_action(pages["candidates"], "候補に登録")
    assert not _kpi_visible(pages["candidates"])
    assert not _section_visible(pages["candidates"],
                                "investment-trusts-section")
    assert not _visible_action(pages["candidates"], "保有銘柄の追加")
    assert not _visible_action(pages["candidates"],
                               "保有銘柄のインポート")
    # 優待: KPI・投資信託・主アクションなし。
    assert not _kpi_visible(pages["benefits"])
    assert not _section_visible(pages["benefits"],
                                "investment-trusts-section")
    for action in ("保有銘柄の追加", "保有銘柄のインポート",
                   "候補に登録"):
        assert not _visible_action(pages["benefits"], action), action
    # すべて: 投資信託・保有の追加／インポート・候補登録。
    assert not _kpi_visible(pages["all"])
    assert _section_visible(pages["all"], "investment-trusts-section")
    assert _visible_action(pages["all"], "保有銘柄の追加")
    assert _visible_action(pages["all"], "保有銘柄のインポート")
    assert _visible_action(pages["all"], "候補に登録")


def test_benefits_mode_rows_are_holding_benefit_only(client, db):
    _seed(db)
    rows = _rows(_get(client, "/stocks/benefits"))
    by_code = {}
    for row in rows:
        by_code.setdefault(row["銘柄コード"], []).append(row)
    # 保有かつ優待ありだけ。集約しないので 1001 は保有行の数だけ。
    assert sorted(by_code) == ["1001", "1008"]
    assert len(by_code["1001"]) == 2
    assert by_code["1001"][0]["優待"] == "あり"
    assert "自社製品" in by_code["1001"][0]["優待内容"]
    assert by_code["1001"][0]["権利確定月"] == "3月・9月"
    assert by_code["1008"][0]["優待内容"] == "カタログギフト"


def test_all_mode_rows_merge_without_duplicates(client, db):
    _seed(db)
    rows = _rows(_get(client, "/stocks/all"))
    by_code = {}
    for row in rows:
        by_code.setdefault(row["銘柄コード"], []).append(row)
    assert Counter(row["銘柄コード"] for row in rows) == Counter(
        EXPECTED_CODES["all"])
    # 保有かつ候補: 保有行だけ（2行）で、希望購入価格・優先度も出る。
    assert len(by_code["1001"]) == 2
    for row in by_code["1001"]:
        assert _numbers(row["現在値"]) == [1000]
        assert _numbers(row["希望購入価格"]) == [900]
        assert row["優先度"] == "A"
        assert row["口座"] in ("特定", "NISA")
    assert {row["証券会社"] for row in by_code["1001"]} == {
        "証券A", "証券B"}
    # 候補のみ: 保有側の列は「―」、候補側の列は値が出る。
    row = by_code["1004"][0]
    assert _numbers(row["現在値"]) == [1800]
    assert _numbers(row["希望購入価格"]) == [1500]
    assert row["優先度"] == "B"
    for label in ("口座", "証券会社", "平均取得単価", "株数",
                  "評価額", "損益額", "損益率", "取得利回り",
                  "年間配当予想"):
        assert row[label] == "―", (label, row[label])
    # 保有のみ: 希望購入価格・優先度は「―」。
    row = by_code["1002"][0]
    assert row["希望購入価格"] == "―"
    assert row["優先度"] == "―"
    assert row["口座"] == "特定"


def test_page_filters_apply_per_mode(client, db):
    _seed(db)
    page = _get(client, "/stocks/holdings", benefit_status="なし")
    assert _codes(page) == ["1002"]
    page = _get(client, "/stocks/holdings", account="NISA")
    assert _codes(page) == ["1001"]
    page = _get(client, "/stocks/benefits", q="1008")
    assert _codes(page) == ["1008"]
    page = _get(client, "/stocks/candidates", priority="B")
    assert _codes(page) == ["1004"]
    page = _get(client, "/stocks/all", q="候補のみ")
    assert sorted(_codes(page)) == ["1004", "1005"]
    # 口座指定では口座の無い候補のみ行は出ない。
    page = _get(client, "/stocks/all", account="特定")
    assert Counter(_codes(page)) == Counter(
        ["1001", "1002", "1006", "1008"])


# ------------------------------------------------------------ CSV

def _export(client, mode, **params):
    r = client.get(f"/stocks/{mode}/export.csv",
                   params=params or None)
    assert r.status_code == 200, (
        f"GET /stocks/{mode}/export.csv -> {r.status_code}")
    assert "text/csv" in r.headers.get("content-type", "")
    assert r.content.startswith(b"\xef\xbb\xbf"), "BOM がありません"
    rows = list(csv.reader(io.StringIO(
        r.content.decode("utf-8-sig"), newline="")))
    assert rows, "CSV が空です"
    return rows


def _csv_by_code(rows):
    header, body = rows[0], rows[1:]
    by_code = {}
    for row in body:
        assert len(row) == len(header), row
        by_code.setdefault(
            row[header.index("銘柄コード")], []).append(
                dict(zip(header, row)))
    return header, by_code


def test_csv_default_columns_and_rows_each_mode(client, db):
    _seed(db)
    for mode in MODES:
        header, by_code = _csv_by_code(_export(client, mode))
        expected = [label for label in EXPECTED_LABELS[mode]
                    if label != "操作"]
        assert header == expected, mode
        codes = [code for code, rows in by_code.items()
                 for _row in rows]
        assert Counter(codes) == Counter(EXPECTED_CODES[mode]), mode
    # 候補 CSV の旧・表外列は含めない。
    header, _by_code = _csv_by_code(_export(client, "candidates"))
    assert "1株配当（会社予想）" not in header
    assert "配当予想の開示日" not in header


def test_csv_applies_filters_each_mode(client, db):
    _seed(db)
    cases = [
        ("holdings", {"benefit_status": "なし"}, ["1002"]),
        ("holdings", {"account": "NISA"}, ["1001"]),
        ("benefits", {"q": "1008"}, ["1008"]),
        ("benefits", {"benefit_status": "なし"}, []),
        ("candidates", {"priority": "B"}, ["1004"]),
        ("candidates", {"policy": "優待"}, ["1004"]),
        ("all", {"q": "候補のみ"}, ["1004", "1005"]),
        ("all", {"benefit_status": "なし"}, ["1002", "1005"]),
        ("all", {"account": "特定"},
         ["1001", "1002", "1006", "1008"]),
    ]
    for mode, params, expected in cases:
        rows = _export(client, mode, **params)
        header = rows[0]
        codes = [row[header.index("銘柄コード")] for row in rows[1:]]
        assert Counter(codes) == Counter(expected), (mode, params)
    # 候補の並び替えも CSV に効く（既存の sort／dir）。
    rows = _export(client, "candidates", sort="code", dir="desc")
    header = rows[0]
    assert [row[header.index("銘柄コード")] for row in rows[1:]] == [
        "1005", "1004", "1001"]


def test_csv_columns_query_limits_columns(client, db):
    _seed(db)
    cases = [
        ("holdings", "code,name,cur_price",
         ["銘柄コード", "銘柄名", "現在値"]),
        ("benefits", "code,benefit_desc,benefit_updated_on",
         ["銘柄コード", "優待内容", "優待更新日"]),
        ("candidates", "code,name,target_price,priority",
         ["銘柄コード", "銘柄名", "希望購入価格", "優先度"]),
        ("all", "code,name,cur_price,target_price,priority",
         ["銘柄コード", "銘柄名", "現在値", "希望購入価格",
          "優先度"]),
        # 操作列を指定しても CSV には出さない。
        ("candidates", "code,name,ops", ["銘柄コード", "銘柄名"]),
        ("benefits", "code,name,ops", ["銘柄コード", "銘柄名"]),
    ]
    for mode, columns, expected in cases:
        rows = _export(client, mode, columns=columns)
        assert rows[0] == expected, (mode, columns)
    # すべてモードの値: 保有かつ候補は両方、候補のみは候補側、
    # 保有のみは希望購入価格・優先度が該当なし。
    _header, by_code = _csv_by_code(_export(
        client, "all",
        columns="code,name,cur_price,target_price,priority"))
    assert len(by_code["1001"]) == 2
    for row in by_code["1001"]:
        assert _numbers(row["希望購入価格"]) == [900]
        assert row["優先度"] == "A"
    assert _numbers(by_code["1004"][0]["希望購入価格"]) == [1500]
    assert by_code["1004"][0]["優先度"] == "B"
    assert by_code["1002"][0]["希望購入価格"] in ("―", "")
    assert by_code["1002"][0]["優先度"] in ("―", "")


def test_csv_button_present_each_mode(client, db):
    _seed(db)
    for mode in MODES:
        page = _get(client, f"/stocks/{mode}")
        assert _visible_action(page, "CSVエクスポート"), mode
        assert f"/stocks/{mode}/export.csv" in page, mode


# ------------------------------------------------------------ モード別保持（Cookie）

def test_existing_filter_cookies_carry_over_per_mode(client, db):
    _seed(db)
    client.cookies.set(
        "filter_holdings", _cookie([("benefit_status", "なし")]))
    client.cookies.set(
        "filter_candidates", _cookie([("priority", "B")]))
    # 既存保存値は保有／購入候補モードへ引き継ぐ。
    assert _codes(_get(client, "/stocks/holdings")) == ["1002"]
    assert _codes(_get(client, "/stocks/candidates")) == ["1004"]
    # 他モードへは漏れない。
    assert Counter(_codes(_get(client, "/stocks/benefits"))) == \
        Counter(EXPECTED_CODES["benefits"])
    assert Counter(_codes(_get(client, "/stocks/all"))) == \
        Counter(EXPECTED_CODES["all"])


def _table_id(client, mode):
    _soup, table = _main_table(_get(client, f"/stocks/{mode}"))
    return table.get("id")


def test_new_mode_filter_cookies_are_separate(client, db):
    _seed(db)
    ids = {mode: _table_id(client, mode) for mode in MODES}
    # 表 id はモード別。保有／購入候補は既存 id のまま。
    assert ids["holdings"] == "holdings"
    assert ids["candidates"] == "candidates"
    assert len(set(ids.values())) == 4, ids
    client.cookies.set(
        f"filter_{ids['benefits']}", _cookie([("q", "1008")]))
    client.cookies.set(
        f"filter_{ids['all']}", _cookie([("q", "候補のみ")]))
    assert _codes(_get(client, "/stocks/benefits")) == ["1008"]
    assert sorted(_codes(_get(client, "/stocks/all"))) == [
        "1004", "1005"]
    # 優待／すべての保存値は保有・購入候補へ漏れない。
    assert Counter(_codes(_get(client, "/stocks/holdings"))) == \
        Counter(EXPECTED_CODES["holdings"])
    assert Counter(_codes(_get(client, "/stocks/candidates"))) == \
        Counter(EXPECTED_CODES["candidates"])


def test_saved_sort_is_per_mode(client, db):
    _seed(db)
    ids = {mode: _table_id(client, mode) for mode in MODES}
    client.cookies.set("sort_holdings", "code:desc")
    client.cookies.set("sort_candidates", "code:desc")
    client.cookies.set(f"sort_{ids['benefits']}", "code:desc")
    client.cookies.set(f"sort_{ids['all']}", "code:desc")
    for mode in MODES:
        codes = _codes(_get(client, f"/stocks/{mode}"))
        assert codes == sorted(codes, reverse=True), (mode, codes)
    # 保有だけ保存があるときは他モードの並びに漏れない
    # （優待の既定はコード昇順）。
    client.cookies.clear()
    client.cookies.set("sort_holdings", "code:desc")
    assert _codes(_get(client, "/stocks/holdings"))[0] == "1008"
    assert _codes(_get(client, "/stocks/benefits"))[0] == "1001"


def test_existing_column_cookies_carry_over(client, db):
    _seed(db)
    # 既存の通常モード列保存（隠す列）が保有／購入候補へ引き継ぐ。
    client.cookies.set("columns_holdings_normal", "broker")
    client.cookies.set("columns_candidates_normal", "memo")
    holdings_labels = _visible_labels(_get(client, "/stocks/holdings"))
    assert "証券会社" not in holdings_labels
    assert "口座" in holdings_labels
    candidate_labels = _visible_labels(
        _get(client, "/stocks/candidates"))
    assert "メモ" not in candidate_labels
    assert "優先度" in candidate_labels
    # 保有側の保存はすべてモードへ漏れない。
    assert "証券会社" in _visible_labels(_get(client, "/stocks/all"))


# ------------------------------------------------------------ 空状態（レビュー推奨）

def _note(page, note_id):
    soup = BeautifulSoup(page, "html.parser")
    el = soup.find(id=note_id)
    assert el is not None, f"#{note_id} がありません"
    visible = (not el.has_attr("hidden")
               and "is-hidden" not in (el.get("class") or []))
    return el.get_text(" ", strip=True), visible


def _seed_candidate_only(db, code="2001"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '候補のみ', '東証')",
        (code,))
    db.execute(
        "INSERT INTO candidates(code, priority) VALUES (%s, 'B')", (code,))
    db.commit()


def _seed_holding_benefit(db, code, status):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '保有銘柄', '東証')",
        (code,))
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', 1000, 100)", (code,))
    db.execute(
        "INSERT INTO benefits(code, benefit_status) VALUES (%s, %s)",
        (code, status))
    db.commit()


def test_all_mode_candidate_only_has_no_holdings_empty_note(client, db):
    # 保有0件でも候補行があるすべてモードで、保有前提の空状態を出さない。
    _seed_candidate_only(db)
    page = _get(client, "/stocks/all")
    assert "2001" in _codes(page)
    text, visible = _note(page, "holdings-none-note")
    assert text == "保有銘柄も購入候補もまだありません。"
    assert not visible
    assert "保有銘柄はまだありません。" not in page
    _text, hf_visible = _note(page, "hf-empty")
    assert not hf_visible


def test_empty_note_wording_per_mode_when_population_empty(client, db):
    cases = [
        ("/stocks/holdings", "holdings-none-note",
         "保有銘柄はまだありません。"),
        ("/stocks/benefits", "holdings-none-note",
         "優待のある保有銘柄はまだありません。"),
        ("/stocks/all", "holdings-none-note",
         "保有銘柄も購入候補もまだありません。"),
        ("/stocks/candidates", "cand-empty-note",
         "購入候補はまだありません。"),
    ]
    for path, note_id, expected in cases:
        text, visible = _note(_get(client, path), note_id)
        assert text == expected, path
        assert visible, path


def test_benefits_mode_empty_note_when_no_benefit_holdings(client, db):
    # 保有はあるが優待ありの母集団が0件なら優待モードだけ注記を出す。
    _seed_holding_benefit(db, "2002", "なし")
    text, visible = _note(_get(client, "/stocks/benefits"),
                          "holdings-none-note")
    assert text == "優待のある保有銘柄はまだありません。"
    assert visible
    _text, visible = _note(_get(client, "/stocks/holdings"),
                           "holdings-none-note")
    assert not visible


def test_filter_empty_note_per_mode_on_initial_render(client, db):
    # 絞り込みで0件の初期描画は、母集団の注記ではなく
    # 「選択した条件に合う〜はありません。」を出す。
    _seed_candidate_only(db)
    _seed_holding_benefit(db, "2003", "あり")
    page = _get(client, "/stocks/all", q="該当なし検索")
    text, visible = _note(page, "hf-empty")
    assert text == "選択した条件に合う銘柄はありません。"
    assert visible
    assert not _note(page, "holdings-none-note")[1]

    page = _get(client, "/stocks/benefits", q="該当なし検索")
    text, visible = _note(page, "hf-empty")
    assert text == "選択した条件に合う銘柄はありません。"
    assert visible
    assert not _note(page, "holdings-none-note")[1]

    page = _get(client, "/stocks/holdings", q="該当なし検索")
    text, visible = _note(page, "hf-empty")
    assert text == "選択した条件に合う保有銘柄はありません。"
    assert visible
    assert not _note(page, "holdings-none-note")[1]

    page = _get(client, "/stocks/candidates", priority="A")
    text, visible = _note(page, "cand-filter-empty-note")
    assert text == "選択した条件に合う購入候補はありません。"
    assert visible
    assert not _note(page, "cand-empty-note")[1]


def test_table_has_no_dead_column_modes_attribute(client, db):
    # 表側の裸の data-column-modes は読まれていないため置かない。
    # 列側（th）の data-column-modes は列表示の判定に使うため残す。
    _seed(db)
    for path in MODE_PATHS:
        _soup, table = _main_table(_get(client, path))
        assert not table.has_attr("data-column-modes"), path
        assert table.has_attr("data-column-mode"), path
        assert all(th.has_attr("data-column-modes")
                   for th in table.select("thead th")), path
