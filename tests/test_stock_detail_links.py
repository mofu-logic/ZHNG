"""銘柄詳細画面（Issue #75）への導線移設のテスト。

仕様の正:
- docs/screens/stock-detail.md「導線と統合」: 保有銘柄一覧の行の
  入口を、銘柄詳細画面を別タブで開く導線へ移設する。履歴の参照と
  保有状態の訂正は銘柄詳細画面の役割とする。サマリーの内部リンク
  （銘柄の騰落数・値動きの大きかった銘柄 Top10・配当予想の変化）
  の飛び先を銘柄詳細画面へ切り替える。
- docs/screens/stock-list.md: 行の入口は「履歴」ボタンではなく、
  銘柄詳細画面を別タブで開く導線にする。
- docs/screens/summary.md「内部リンク」: 到達した購入候補→購入候補、
  優待期限アラート→優待メモは従来どおり。「バッチ取得結果」節は
  #635 で削除され、通常時はデータ更新へのリンクも出ない。

対象の振る舞い:
1. 保有銘柄一覧の各行では、銘柄名が /stocks/{銘柄コード} を
   別タブで開くリンクになっており、行の操作ボタン・リンクは
   一切無い（「履歴」「判断の編集」「実績に合わせる」ボタンと
   「銘柄詳細」リンクはいずれも行から無くなる。2026-12-08 決定）。
2. サマリーの銘柄の騰落数・値動きの大きかった銘柄 Top10・配当予想
   の変化の各節で、銘柄へのリンクの飛び先が
   /orders-and-stock-events ではなく /stocks/{銘柄コード} になる。
   それ以外の内部リンクは従来どおりであること。

行の導線は銘柄名リンクであり、リンクテキストは銘柄名で固定
する。href、別タブ（target="_blank"）、rel="noopener" を確認する。
行の導線は行フラグメント（GET /stocks/holdings/rows、
dashboard_rows.html）と一覧ページ本体（GET /）の両方で確認する
（行はサーバ側で組み立てて差し替える方式のため）。

サマリーのシードは tests/test_summary_sections_295.py の流儀に
合わせる。優待期限は相対日付（今日＋5日）で作り、実時刻そのもの
には依存しない。
"""
from datetime import date, datetime, timedelta

from bs4 import BeautifulSoup

from app.config import JST
from conftest import seed_settings, seed_stock_holding

HELD_CODE = "9999"
HELD_NAME = "テスト銘柄"
OTHER_CODE = "1111"
OTHER_NAME = "別銘柄"
CANDIDATE_CODE = "7777"
CANDIDATE_NAME = "候補銘柄"

COUNTS_HEADING = "銘柄の騰落数"
MOVERS_HEADING = "値動きの大きかった銘柄 Top10"
CHANGES_HEADING = "配当予想の変化"
CANDIDATES_HEADING = "希望購入価格に到達した購入候補"
DEADLINE_HEADING = "優待期限アラート"
OLD_DESTINATION = "/orders-and-stock-events"


# ---------------------------------------------------------------- helpers

def _soup(page_html):
    return BeautifulSoup(page_html, "html.parser")


def _anchors(html_fragment):
    """フラグメント内の (href, target, テキスト) の一覧。"""
    return [
        (a.get("href"), a.get("target"), a.get_text(strip=True))
        for a in _soup(html_fragment).find_all("a")
    ]


def _detail_links(html_fragment, code):
    """銘柄詳細 /stocks/{code} へのリンクだけを抜き出す。"""
    return [
        (href, target, text)
        for href, target, text in _anchors(html_fragment)
        if href == f"/stocks/{code}"
    ]


def _rows(html_fragment):
    """行フラグメント／ページ内の <tr> を HTML 文字列のリストで返す。"""
    return [str(tr) for tr in _soup(html_fragment).find_all("tr")]


def _row_for(html_fragment, code):
    """銘柄コード code を含む行の HTML を返す。"""
    for row in _rows(html_fragment):
        if code in row:
            return row
    raise AssertionError(f"銘柄コード {code} の行がありません")


def _section(page_html, heading):
    """サマリーの見出し（h2）から次の h2 までの HTML 文字列。"""
    soup = _soup(page_html)
    for h in soup.find_all("h2"):
        if h.get_text(strip=True) == heading:
            parts = [str(h)]
            for sib in h.next_siblings:
                if getattr(sib, "name", None) == "h2":
                    break
                parts.append(str(sib))
            return "".join(parts)
    raise AssertionError(f"見出しが見つかりません: {heading}")


def _section_links(section_html):
    """節内の (href, テキスト) の一覧。"""
    return [
        (href, text) for href, _target, text in _anchors(section_html)
    ]


def _seed_two_holdings(db):
    seed_settings(db)
    seed_stock_holding(db, code=HELD_CODE, name=HELD_NAME)
    seed_stock_holding(db, code=OTHER_CODE, name=OTHER_NAME)


def _seed_summary_scenario(db, client):
    """サマリーの全節に中身が出る状態を作る。

    tests/test_summary_sections_295.py の _seed_full_scenario と同じ。
    """
    seed_settings(db)
    seed_stock_holding(db)  # 9999 テスト銘柄（保有・優待あり）
    run_id = db.execute(
        "INSERT INTO fetch_runs(started_at, finished_at, ok_count, ng_count,"
        " note, total_count, done_count) VALUES (now(), now(), 2, 0,"
        " 'batch', 2, 2) RETURNING id"
    ).fetchone()["id"]
    for snap_date, close, prev_close, yld in [
        (date(2026, 11, 24), 900, 890, 4.2),
        (date(2026, 11, 25), 1000, 900, 5.0),
    ]:
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " prev_close, dividend_yield) VALUES ('9999', %s, %s, %s, %s)",
            (snap_date, close, prev_close, yld),
        )
    db.execute(
        "INSERT INTO dividend_changes(run_id, code, old_div, new_div)"
        " VALUES (%s, '9999', 40, 50)",
        (run_id,),
    )
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('7777', '候補銘柄', '東証')"
    )
    db.execute(
        "INSERT INTO candidates(code, priority) VALUES ('7777', 'A')")
    db.execute(
        "INSERT INTO stock_judgments(code, target_price)"
        " VALUES ('7777', 1200)"
    )
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price, prev_close)"
        " VALUES ('7777', '2026-11-25', 1100, 1000)"
    )
    db.commit()
    deadline = (
        datetime.now(JST).date() + timedelta(days=5)
    ).isoformat()
    r = client.put(
        "/api/v1/benefit-memos/9999", json={"application_deadline": deadline}
    )
    assert r.status_code == 200


# ------------------------------------------- 1. 保有銘柄一覧の行の入口

def test_holdings_row_links_to_stock_detail_in_new_tab(client, db):
    # 行フラグメント: 銘柄名がその銘柄の詳細画面へのリンクになって
    # おり、別タブで開く（target="_blank"、rel="noopener"）。
    _seed_two_holdings(db)
    rows_html = client.get("/stocks/holdings/rows").text
    for code, name in ((HELD_CODE, HELD_NAME), (OTHER_CODE, OTHER_NAME)):
        links = [
            a for a in _soup(_row_for(rows_html, code)).find_all("a")
            if a.get_text(strip=True) == name
        ]
        assert links, f"{code} の銘柄名がリンクになっていません"
        href, target, _text = _anchors(str(links[0]))[0] if False else (links[0].get("href"), links[0].get("target"), None)
        assert href == f"/stocks/{code}", links[0]
        assert target == "_blank", links[0]
        assert "noopener" in (links[0].get("rel") or []), links[0]


def test_holdings_page_row_links_to_stock_detail_in_new_tab(client, db):
    # 一覧ページ本体（初期表示の行）でも銘柄名が同じ導線になる。
    _seed_two_holdings(db)
    page = client.get("/").text
    links = [
        a for a in _soup(_row_for(page, HELD_CODE)).find_all("a")
        if a.get_text(strip=True) == HELD_NAME
    ]
    assert links, "一覧ページの行で銘柄名がリンクになっていません"
    assert links[0].get("href") == f"/stocks/{HELD_CODE}"
    assert links[0].get("target") == "_blank"
    assert "noopener" in (links[0].get("rel") or [])


def test_holdings_row_detail_link_uses_own_code(client, db):
    # 複数行あるとき、各行の銘柄名リンクは自銘柄の詳細を指す。
    _seed_two_holdings(db)
    rows_html = client.get("/stocks/holdings/rows").text
    row = _row_for(rows_html, OTHER_CODE)
    links = [
        a for a in _soup(row).find_all("a")
        if a.get_text(strip=True) == OTHER_NAME
    ]
    assert links and links[0].get("href") == f"/stocks/{OTHER_CODE}"
    assert not _detail_links(row, HELD_CODE)


def test_holdings_row_has_no_history_button(client, db):
    # 「履歴」ボタン（保有イベント履歴ダイアログの入口）は行から無くなる。
    _seed_two_holdings(db)
    for html_fragment in (
        client.get("/stocks/holdings/rows").text,
        _row_for(client.get("/").text, HELD_CODE),
    ):
        assert "data-holding-history" not in html_fragment
        buttons = _soup(html_fragment).find_all("button")
        assert all(
            b.get_text(strip=True) != "履歴" for b in buttons
        ), "行に「履歴」ボタンが残っています"


def test_holdings_row_has_no_action_buttons(client, db):
    # 2026-12-08 決定: 行の操作ボタン・リンクは一切置かない。
    # 「判断の編集」「実績に合わせる」ボタンと「銘柄詳細」リンクは
    # いずれも行から無くなる（導線は銘柄名リンクに一本化）。
    _seed_two_holdings(db)
    row = _row_for(client.get("/stocks/holdings/rows").text, HELD_CODE)
    # #956: 優待モードの「優待を編集」だけは行に置く。
    buttons = _soup(row).find_all("button")
    assert [b.get_text(strip=True) for b in buttons] == ["優待を編集"]
    assert "data-edit-judgment" not in row
    assert "data-holding-align" not in row
    texts = [a.get_text(strip=True) for a in _soup(row).find_all("a")]
    assert "銘柄詳細" not in texts
    assert "判断の編集" not in row
    assert "実績に合わせる" not in row


# ------------------------------------------- 2. サマリーの内部リンク

def test_summary_counts_section_has_no_orders_link(client, db):
    # 銘柄の騰落数の節から注文と株式イベントへのリンクは無くなる
    # （この節の飛び先は銘柄詳細への切り替え対象）。
    _seed_summary_scenario(db, client)
    section = _section(client.get("/summary").text, COUNTS_HEADING)
    hrefs = [href for href, _text in _section_links(section)]
    assert OLD_DESTINATION not in hrefs


def test_summary_movers_name_links_to_stock_detail(client, db):
    _seed_summary_scenario(db, client)
    section = _section(client.get("/summary").text, MOVERS_HEADING)
    links = _section_links(section)
    assert (f"/stocks/{HELD_CODE}", HELD_NAME) in links
    hrefs = [href for href, _text in links]
    assert OLD_DESTINATION not in hrefs


def test_summary_changes_name_links_to_stock_detail(client, db):
    _seed_summary_scenario(db, client)
    section = _section(client.get("/summary").text, CHANGES_HEADING)
    links = _section_links(section)
    assert (f"/stocks/{HELD_CODE}", HELD_NAME) in links
    hrefs = [href for href, _text in links]
    assert OLD_DESTINATION not in hrefs


def test_summary_no_batch_section_or_data_link_when_normal(client, db):
    # #635: 通常時は「バッチ取得結果」節もデータ更新へのリンクも無い。
    _seed_summary_scenario(db, client)
    page = client.get("/summary").text
    assert "バッチ取得結果" not in page
    assert ("/data", "データ更新画面を開く") not in _section_links(page)


def test_summary_candidate_name_links_to_stock_detail(client, db):
    # 統一仕様（#788）: 到達した購入候補の銘柄名も銘柄詳細へ別タブ。
    _seed_summary_scenario(db, client)
    section = _section(client.get("/summary").text, CANDIDATES_HEADING)
    assert ("/stocks/7777", CANDIDATE_NAME) in _section_links(section)


def test_summary_deadline_name_links_to_stock_detail(client, db):
    # 統一仕様（#788）: 優待期限アラートの銘柄名も銘柄詳細へ別タブ。
    _seed_summary_scenario(db, client)
    section = _section(client.get("/summary").text, DEADLINE_HEADING)
    assert (f"/stocks/{HELD_CODE}", HELD_NAME) in _section_links(section)


def test_summary_movers_code_link_to_yahoo_preserved(client, db):
    # 銘柄コードの Yahoo!ファイナンスへの外部リンクは現行どおり維持する。
    _seed_summary_scenario(db, client)
    section = _section(client.get("/summary").text, MOVERS_HEADING)
    assert (
        "https://finance.yahoo.co.jp/quote/9999", "9999"
    ) in _section_links(section)
