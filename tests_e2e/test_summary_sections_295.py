"""サマリー画面の是正（#295）の E2E。

画面仕様 docs/screens/summary.md と是正仕様（2026-12-07）を
実ブラウザで確認する:
1. 節の並び順と節名「保有銘柄の業種別比率」。
2. 希望購入価格に到達した購入候補と優待期限アラートは、対象が
   ない場合も節を毎回表示し、.section-body の中の .note で
   空状態を示す。
3. 内部リンク（データ更新／注文と株式イベント／購入候補／優待メモ）
   をクリックして遷移する。
4. 冒頭の更新日時表示がない。

シードは tests_e2e/conftest.py の最小シード（1111 テスト電気・
2222 サンプル食品・3333 モデル銀行を保有）に、本ファイルで
スナップショット等を足す。優待期限は相対日付（今日＋5日）で作り、
実時刻そのものには依存しない。
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg
from playwright.sync_api import expect

EXPECTED_ORDER = [
    "バッチ取得結果",
    "日経平均",
    "銘柄の騰落数",
    "値動きの大きかった銘柄 Top10",
    "配当予想の変化",
    "希望購入価格に到達した購入候補",
    "優待期限アラート",
    "保有銘柄の業種別比率",
]

CANDIDATES_EMPTY = "希望購入価格に到達した購入候補はまだありません。"
DEADLINE_EMPTY = "期限が近い優待はまだありません。"


def _h2_texts(page):
    return [
        t.strip()
        for t in page.locator("h2").all_text_contents()
    ]


def _section(page, heading):
    """見出し h2 の直後の .section-body 要素を返すロケータ。"""
    return page.locator(f"h2:text-is('{heading}') + .section-body")


def _seed_movers(db_url):
    """騰落数と Top10 が出るよう、保有銘柄のスナップショットを2日分入れる。"""
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " prev_close, dividend_yield) VALUES"
            " ('1111', '2026-11-24', 900, 890, 4.2),"
            " ('1111', '2026-11-25', 1000, 900, 5.0),"
            " ('2222', '2026-11-24', 1600, 1500, 3.0),"
            " ('2222', '2026-11-25', 1500, 1600, 3.0),"
            " ('N225', '2026-11-25', 58000, 57000, NULL)"
            " ON CONFLICT (code, snap_date) DO NOTHING"
        )
        conn.execute(
            "INSERT INTO fetch_runs(started_at, finished_at, ok_count,"
            " ng_count, note, total_count, done_count)"
            " VALUES (now(), now(), 2, 0, 'batch', 2, 2)"
        )
        conn.commit()


def _seed_candidate_hit(db_url):
    """4444 ノート工業を到達候補にする（現在値1500 <= 希望2000）。"""
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code, target_price, priority)"
            " VALUES ('4444', 2000, 'A')"
            " ON CONFLICT (code) DO UPDATE SET"
            " target_price = EXCLUDED.target_price,"
            " priority = EXCLUDED.priority"
        )
        conn.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES ('4444', '2026-01-05', 1500)"
        )
        conn.commit()


def _seed_deadline_alert(db_url):
    """1111（保有・優待あり）に今日+5日の期限を入れ、後始末用に返す。"""
    deadline = (
        datetime.now(ZoneInfo("Asia/Tokyo")).date()
        + timedelta(days=5)
    )
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "UPDATE benefits SET deadline_1 = %s WHERE code = '1111'",
            (deadline,),
        )
        conn.commit()
    return deadline


def _clear_deadline_alert(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "UPDATE benefits SET deadline_1 = NULL WHERE code = '1111'"
        )
        conn.commit()


# ------------------------------------------------------------ 節の並び・節名

def test_summary_section_order_and_industry_name(page, app_server, db_url):
    _seed_movers(db_url)
    page.goto(app_server + "/summary")
    assert _h2_texts(page) == EXPECTED_ORDER


def test_summary_no_updated_at_header(page, app_server, db_url):
    _seed_movers(db_url)
    page.goto(app_server + "/summary")
    expect(page.get_by_text("更新日時")).to_have_count(0)


# ------------------------------------------------------------ 空状態（常時表示）

def test_summary_empty_states_always_shown(page, app_server, db_url):
    # 既定シードでは到達候補も期限アラートも無いが、節は毎回出る。
    # benefits は conftest の TRUNCATE 対象だが、念のため期限を消す。
    _clear_deadline_alert(db_url)
    page.goto(app_server + "/summary")
    titles = _h2_texts(page)
    assert "希望購入価格に到達した購入候補" in titles
    assert "優待期限アラート" in titles
    expect(
        _section(page, "希望購入価格に到達した購入候補")
        .locator(".note")
    ).to_have_text(CANDIDATES_EMPTY)
    expect(
        _section(page, "優待期限アラート").locator(".note")
    ).to_have_text(DEADLINE_EMPTY)


# ------------------------------------------------------------ 内部リンクの遷移

def test_summary_batch_link_navigates_to_data(page, app_server, db_url):
    _seed_movers(db_url)
    page.goto(app_server + "/summary")
    page.get_by_role("link", name="データ更新画面を開く").click()
    page.wait_for_url(app_server + "/data")
    expect(page.locator("body")).to_contain_text("データ更新")


def test_summary_counts_link_navigates_to_orders_and_stock_events(
        page, app_server, db_url):
    _seed_movers(db_url)
    page.goto(app_server + "/summary")
    page.get_by_role("link", name="注文と株式イベントを開く").click()
    page.wait_for_url(app_server + "/orders-and-stock-events")


def test_summary_mover_name_link_navigates_to_orders_and_stock_events(
        page, app_server, db_url):
    _seed_movers(db_url)
    page.goto(app_server + "/summary")
    section = _section(page, "値動きの大きかった銘柄 Top10")
    section.get_by_role("link", name="テスト電気").click()
    page.wait_for_url(app_server + "/orders-and-stock-events")


def test_summary_candidate_name_link_navigates_to_candidates(
        page, app_server, db_url):
    _seed_candidate_hit(db_url)
    page.goto(app_server + "/summary")
    section = _section(page, "希望購入価格に到達した購入候補")
    section.get_by_role("link", name="ノート工業").click()
    page.wait_for_url(app_server + "/candidates")


def test_summary_deadline_name_link_navigates_to_benefit_memos(
        page, app_server, db_url):
    _seed_deadline_alert(db_url)
    try:
        page.goto(app_server + "/summary")
        section = _section(page, "優待期限アラート")
        section.get_by_role("link", name="テスト電気").click()
        page.wait_for_url(app_server + "/benefit-memos")
    finally:
        _clear_deadline_alert(db_url)
