"""優待メモ画面の是正（docs/screens/benefit-memos.md）の E2E。

単体テスト（tests/test_benefit_memos_display_fix.py）では固定
できない、実ブラウザでの振る舞いを確認する:

- 一覧表の列が新しい構成で、表示する回（直近の回）の日付だけが
  行に出ること。
- フィルタ「配達待ちのみ」のチェック変更で、ページ全体を
  再読み込みせずに行が差し替わり、件数表示が連動すること
  （絞り込みはサーバ側）。
- 表示中の回の期限が設定日数以内（既定30日）の行では、期限の
  値に注意色のタグ（.tag.attention）が付くこと。対象外の行には
  付かないこと。

日付は「今日」（JST）からの相対で作り、実時刻には依存しない。
シード（tests_e2e/conftest.py）に追加投入する:
- 1111 テスト電気: 保有・優待あり。期限は 1回目 +60日／2回目 +10日
  → 表示する回は2回目。配達待ちではない。
- 2222 サンプル食品: 保有・優待 未設定→ありに変更。期限なし
  （自動配送型）、優待品到着日は 1回目 -80日／2回目 -20日
  → 表示する回は2回目。配達待ち。
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg
from playwright.sync_api import expect

ROWS = "#benefit-memos tbody tr"


def _in(days):
    today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    return (today + timedelta(days=days)).isoformat()


def _seed_memos(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "UPDATE benefits SET shareholder_no='S-1111',"
            " deadline_1=%s, deadline_2=%s,"
            " form_arrival_1=%s, form_arrival_2=%s,"
            " item_arrival_1=%s, item_arrival_2=%s,"
            " delivery_waiting=FALSE, handling_status='申込書待ち'"
            " WHERE code='1111'",
            (_in(60), _in(10), _in(-100), _in(-90), _in(-80), _in(-70)),
        )
        conn.execute(
            "UPDATE benefits SET benefit_status='あり',"
            " shareholder_no='S-2222',"
            " form_arrival_1=%s, form_arrival_2=%s,"
            " item_arrival_1=%s, item_arrival_2=%s,"
            " delivery_waiting=TRUE, handling_status='配送待ち'"
            " WHERE code='2222'",
            (_in(-100), _in(-90), _in(-80), _in(-20)),
        )
        conn.commit()


def _codes(page):
    cells = page.locator("#benefit-memos tbody td.code")
    return [cells.nth(i).inner_text().split()[0]
            for i in range(cells.count())]


def _row_text(page, code):
    rows = page.locator(ROWS)
    for i in range(rows.count()):
        text = rows.nth(i).inner_text()
        if code in text:
            return text
    raise AssertionError(f"code={code} の行がありません")


def test_benefit_memos_columns_and_display_round(page, app_server, db_url):
    _seed_memos(db_url)
    page.goto(app_server + "/benefit-memos")
    expect(page.locator(ROWS)).to_have_count(2)

    headers = page.locator("#benefit-memos thead th")
    labels = [headers.nth(i).inner_text().strip()
              for i in range(headers.count())]
    assert labels == [
        "銘柄コード", "銘柄名", "株主番号", "期限", "配達待ち",
        "ステータス", "申込書到着日", "優待品到着日", "",
    ], labels

    # 1111: 表示する回は期限の近い2回目。その回の日付だけが出る。
    text = _row_text(page, "1111")
    assert _in(10) in text and _in(-90) in text and _in(-70) in text
    assert _in(60) not in text
    assert _in(-100) not in text and _in(-80) not in text

    # 2222: 自動配送型は優待品到着日の遅い2回目が出る。
    text = _row_text(page, "2222")
    assert _in(-20) in text and _in(-90) in text
    assert _in(-80) not in text and _in(-100) not in text


def test_benefit_memos_deadline_attention_tag(page, app_server, db_url):
    _seed_memos(db_url)
    page.goto(app_server + "/benefit-memos")
    expect(page.locator(ROWS)).to_have_count(2)

    # 1111 の表示中の期限（+10日、既定30日以内）は注意タグ付き。
    tag = page.locator(
        "#benefit-memos tbody .tag.attention", has_text=_in(10))
    expect(tag).to_have_count(1)

    # 2222 は期限が無い（自動配送型）のでタグは付かない。
    row = page.locator(ROWS).filter(has_text="2222")
    expect(row.locator(".tag.attention")).to_have_count(0)


def test_benefit_memos_waiting_filter_without_reload(
        page, app_server, db_url):
    _seed_memos(db_url)
    page.goto(app_server + "/benefit-memos")
    expect(page.locator(ROWS)).to_have_count(2)
    expect(page.locator("#memo-count")).to_contain_text("データ数：2件")

    page.evaluate("window.__no_reload_marker = 42")
    url_before = page.url

    box = page.locator("label", has_text="配達待ちのみ").locator(
        "input[type='checkbox']").first
    box.check()
    # 配達待ちの 2222 だけに絞られ、件数も連動する（再読み込みなし）。
    expect(page.locator(ROWS)).to_have_count(1)
    assert _codes(page) == ["2222"]
    expect(page.locator("#memo-count")).to_contain_text("データ数：1件")
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42

    # チェックを外すと全件に戻る。
    box.uncheck()
    expect(page.locator(ROWS)).to_have_count(2)
    expect(page.locator("#memo-count")).to_contain_text("データ数：2件")
    assert page.evaluate("window.__no_reload_marker") == 42
