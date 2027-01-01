"""Issue #295 是正: サマリー画面（/summary）の節構成・内部リンクのテスト。

仕様の正は docs/screens/summary.md と是正仕様（2026-12-07）:
1. 節の並び順は 株式相場表の取り込み／銘柄の騰落数／
   値動きの大きかった銘柄 Top10／配当予想の変化／
   希望購入価格に到達した購入候補／優待期限アラート／
   保有銘柄の業種別比率 とする。
2. 節名「業種別比率」は「保有銘柄の業種別比率」に変更する。
3. 希望購入価格に到達した購入候補と優待期限アラートは、対象が
   ない場合も節を毎回表示し、.section-body の中に .note で
   空状態を示す（文言は各テスト参照）。
4. 内部リンクを付ける（データ更新／銘柄詳細／購入候補／
   優待メモ）。銘柄の騰落数・Top10・配当予想の変化の銘柄リンクは
   銘柄詳細画面（/stocks/{銘柄コード}）へ切り替える（Issue #75 の
   導線移設で更新）。銘柄コードの Yahoo!ファイナンスへの外部リンク
   （code_link）は現行どおり維持する。
5. 冒頭の更新日時表示を削除する。

シードは既存のサマリーテスト（tests/test_endpoints.py の
test_summary_page 等）の流儀に合わせる。優待期限は相対日付
（今日＋5日）で作り、実時刻そのものには依存しない
（tests/test_benefit_deadline_alert.py と同じ流儀）。
"""
import re
from datetime import date, datetime, timedelta

from bs4 import BeautifulSoup

from app.config import JST
from conftest import seed_settings, seed_stock_holding

EXPECTED_ORDER = [
    "KPIカード",
    "株式相場表の取り込み",
    "銘柄の騰落数",
    "値動きの大きかった銘柄 Top10",
    "配当予想の変化",
    "保有株のニュース",
    "希望購入価格に到達した購入候補",
    "優待期限アラート",
    "資産の推移",
    "保有銘柄の業種別比率",
]

CANDIDATES_HEADING = "希望購入価格に到達した購入候補"
DEADLINE_HEADING = "優待期限アラート"
CANDIDATES_EMPTY = "希望購入価格に到達した購入候補はまだありません。"
DEADLINE_EMPTY = "期限が近い優待はまだありません。"


def _soup(page_html):
    return BeautifulSoup(page_html, "html.parser")


def _h2_titles(page_html):
    soup = _soup(page_html)
    return [h.get_text(strip=True) for h in soup.find_all("h2")]


def _section(page_html, heading):
    """見出し（h2）から次の h2 までの HTML 文字列を返す。"""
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


def _section_body_note_texts(page_html, heading):
    """節の .section-body の中にある .note のテキスト一覧を返す。"""
    soup = _soup(page_html)
    for h in soup.find_all("h2"):
        if h.get_text(strip=True) == heading:
            body = h.find_next_sibling("div", class_="section-body")
            assert body is not None, f"節に .section-body がありません: {heading}"
            return [
                n.get_text(strip=True)
                for n in body.find_all(class_="note")
            ]
    raise AssertionError(f"見出しが見つかりません: {heading}")


def _links(section_html):
    """(href, テキスト) の一覧を返す。"""
    soup = _soup(section_html)
    return [
        (a.get("href"), a.get_text(strip=True))
        for a in soup.find_all("a")
    ]


def _seed_full_scenario(db, client):
    """全節に中身が出る状態を作る（保有・バッチ・スナップショット・
    配当変化・到達候補・期限アラート）。"""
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
    # 希望購入価格に到達した購入候補: 7777、現在値1100 <= 希望1200。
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
    # 優待期限アラート: 保有中の 9999 に今日+5日の期限を設定する。
    deadline = (
        datetime.now(JST).date() + timedelta(days=5)
    ).isoformat()
    r = client.put(
        "/api/v1/benefit-memos/9999", json={"application_deadline": deadline}
    )
    assert r.status_code == 200


# ------------------------------------------------------------ 節の並び・節名

def test_summary_section_order(client, db):
    _seed_full_scenario(db, client)
    titles = _h2_titles(client.get("/summary").text)
    assert titles == EXPECTED_ORDER


def test_summary_industry_section_renamed(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    titles = _h2_titles(client.get("/summary").text)
    assert "保有銘柄の業種別比率" in titles
    assert "業種別比率" not in titles


# ------------------------------------------------------------ 空状態（常時表示）

def test_summary_candidates_section_always_shown_with_empty_note(
        client, db):
    # 到達した購入候補が無い状態でも節自体を表示し、
    # .section-body の中の .note で空状態を示す。
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/summary").text
    assert CANDIDATES_HEADING in _h2_titles(page)
    notes = _section_body_note_texts(page, CANDIDATES_HEADING)
    assert CANDIDATES_EMPTY in notes


def test_summary_deadline_section_always_shown_with_empty_note(
        client, db):
    # 期限が近い優待が無い状態でも節自体を表示し、
    # .section-body の中の .note で空状態を示す。
    # benefits は conftest の TRUNCATE 対象に含まれるため、
    # 期限（benefits.application_deadline）は他テストから残らない。
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/summary").text
    assert DEADLINE_HEADING in _h2_titles(page)
    notes = _section_body_note_texts(page, DEADLINE_HEADING)
    assert DEADLINE_EMPTY in notes


def test_summary_no_empty_note_when_candidates_hit(client, db):
    _seed_full_scenario(db, client)
    page = client.get("/summary").text
    notes = _section_body_note_texts(page, CANDIDATES_HEADING)
    assert CANDIDATES_EMPTY not in notes
    assert "候補銘柄" in _section(page, CANDIDATES_HEADING)


def test_summary_no_empty_note_when_deadline_alert(client, db):
    _seed_full_scenario(db, client)
    page = client.get("/summary").text
    notes = _section_body_note_texts(page, DEADLINE_HEADING)
    assert DEADLINE_EMPTY not in notes
    assert "テスト銘柄" in _section(page, DEADLINE_HEADING)


# ------------------------------------------------------------ 内部リンク

# ------------------------------------------------------------ 冒頭の注意文（#635）

def test_summary_no_batch_section_or_warning_when_normal(client, db):
    # 夜間バッチ成功・祝日取得成功の通常時は、「バッチ取得結果」節も
    # 冒頭の注意文も出ない（#635）。
    _seed_full_scenario(db, client)
    page = client.get("/summary").text
    assert "バッチ取得結果" not in _h2_titles(page)
    assert "夜間バッチで失敗" not in page
    assert "祝日の取得に失敗" not in page
    assert "データ更新画面を開く" not in page


def test_summary_no_warning_when_no_batch_yet(client, db):
    # 完了したバッチが無い場合も通常時として何も出さない（#635）。
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/summary").text
    assert "バッチ取得結果" not in _h2_titles(page)
    assert "完了したバッチ" not in page
    assert "夜間バッチで失敗" not in page


def test_summary_batch_failure_warning_at_top(client, db):
    # 直近の完了済み夜間バッチに失敗があるときだけ、冒頭（最初の節の
    # 前）に失敗件数とデータ更新画面へのリンクを1行で出す（#635）。
    _seed_full_scenario(db, client)
    db.execute(
        "INSERT INTO fetch_runs(started_at, finished_at, ok_count, ng_count,"
        " note, total_count, done_count) VALUES (now(), now(), 1, 3,"
        " 'batch / RuntimeError: boom', 4, 4)"
    )
    db.commit()
    page = client.get("/summary").text
    assert "バッチ取得結果" not in _h2_titles(page)
    assert page.index("夜間バッチで失敗が3件ありました") < page.index(
        "<h2>株式相場表の取り込み</h2>")
    assert ("/data", "データ更新画面を開く") in _links(page)


def test_summary_manual_failure_is_not_batch_warning(client, db):
    # 手動取得の失敗は夜間バッチ失敗ではないため注意文を出さない。
    seed_settings(db)
    seed_stock_holding(db)
    db.execute(
        "INSERT INTO fetch_runs(started_at, finished_at, ok_count, ng_count,"
        " note, total_count, done_count) VALUES (now(), now(), 0, 2,"
        " 'manual / RuntimeError: boom', 2, 2)"
    )
    db.commit()
    page = client.get("/summary").text
    assert "夜間バッチで失敗" not in page


def test_summary_holiday_failure_warning_at_top(client, db):
    # 祝日の取得に失敗しているときは、冒頭に現行文言の注意文を出す。
    seed_settings(db)
    seed_stock_holding(db)
    db.execute(
        "INSERT INTO trading_calendar_state(id, refresh_failed)"
        " VALUES (1, TRUE)"
    )
    db.commit()
    page = client.get("/summary").text
    warning = (
        "祝日の取得に失敗しました。取引日の判定は保持済みのデータ"
        "（無い場合は土日）で続けています。"
    )
    assert page.index(warning) < page.index("<h2>株式相場表の取り込み</h2>")


def test_summary_counts_section_has_no_orders_link(client, db):
    # 銘柄の騰落数の節には銘柄単位のリンクが無いため、導線移設後は
    # 節内に注文と株式イベントへのリンクが無いことだけを固定する。
    _seed_full_scenario(db, client)
    section = _section(client.get("/summary").text, "銘柄の騰落数")
    hrefs = [href for href, _text in _links(section)]
    assert "/orders-and-stock-events" not in hrefs


def test_summary_movers_name_links_to_stock_detail(client, db):
    _seed_full_scenario(db, client)
    section = _section(
        client.get("/summary").text, "値動きの大きかった銘柄 Top10")
    assert (
        "/stocks/9999", "テスト銘柄"
    ) in _links(section)


def test_summary_changes_name_links_to_stock_detail(client, db):
    _seed_full_scenario(db, client)
    section = _section(client.get("/summary").text, "配当予想の変化")
    assert (
        "/stocks/9999", "テスト銘柄"
    ) in _links(section)


def test_summary_candidate_name_links_to_stock_detail(client, db):
    _seed_full_scenario(db, client)
    section = _section(client.get("/summary").text, CANDIDATES_HEADING)
    assert ("/stocks/7777", "候補銘柄") in _links(section)


def test_summary_deadline_name_links_to_stock_detail(client, db):
    _seed_full_scenario(db, client)
    section = _section(client.get("/summary").text, DEADLINE_HEADING)
    assert ("/stocks/9999", "テスト銘柄") in _links(section)


def test_summary_code_link_to_yahoo_preserved(client, db):
    # 銘柄コードの Yahoo!ファイナンスへの外部リンクは現行どおり維持する。
    _seed_full_scenario(db, client)
    section = _section(
        client.get("/summary").text, "値動きの大きかった銘柄 Top10")
    assert (
        "https://finance.yahoo.co.jp/quote/9999", "9999"
    ) in _links(section)


# ------------------------------------------------------------ 更新日時表示の削除

def test_summary_no_updated_at_header(client, db):
    # バッチ完了後（更新日時が出る条件）でも冒頭に更新日時を表示しない。
    _seed_full_scenario(db, client)
    page = client.get("/summary").text
    assert "更新日時" not in page
    assert not re.search(r"更新日時：", page)
