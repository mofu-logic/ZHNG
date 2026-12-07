"""優待メモ画面の是正（docs/screens/benefit-memos.md）: 一覧表の列の
整理、直近の回だけの表示、フィルタ「配達待ちのみ」、期限が近い行の
注意タグ。

仕様（画面仕様 docs/screens/benefit-memos.md が正本）:

1. 一覧表から「優待」列を削除する。変更後の列は
   銘柄コード／銘柄名／株主番号／期限／配達待ち／ステータス／
   申込書到着日／優待品到着日（＋操作列）。
2. 表には直近の回だけを出す。「期限2」「申込書到着日2」
   「優待品到着日2」の列は表から無くす。データは2回分を持つまま
   （API は従来どおり2回分を返し、編集ダイアログでは両方の回を
   扱える）。表示する回は次の定義で選ぶ:
   - 期限がある銘柄は期限で選ぶ: 今日以降で最も近い期限の回。
     両方とも過ぎていたら期限の遅い方。
   - 期限が無い自動配送型は、優待品到着日が入っている遅い方の回。
   - 片方の回だけに期限または優待品到着日が入っている場合は
     その回。
   表示する回の期限・申込書到着日・優待品到着日がそろって出る
   （回をまたいで混ぜない）。
3. フィルタ「配達待ちのみ」を追加する。配達待ちの行だけに
   絞り込む。絞り込みはサーバ側で行い、行フラグメント
   （GET /benefit-memos/rows）が条件に合う行だけを返す
   （部分更新で差し替える方式。クエリは waiting=1。既存の
   マスタ画面の dividend=1 / benefit=1 / held=1 と同じ流儀）。
4. 期限が近い行は、表示中の回に期限があり、その期限が設定日数
   以内（期限切れを含む）のとき、期限の値に注意色のタグ
   （.tag.attention）を付ける。設定キーは
   benefit_deadline_alert_days（サマリーの優待期限アラートと共通）。
   表示していない回の期限では付けない。

日付はすべて「今日」（JST）からの相対で作り、実時刻の値そのもの
には依存しない（test_benefit_deadline_alert.py と同じ流儀）。
"""
import re
from datetime import datetime, timedelta

from app.config import JST
from conftest import seed_stock_holding

SETTING_KEY = "benefit_deadline_alert_days"
KPI_PAYLOAD = dict(
    tax_rate_pct=20.315, target_dividend_total=1200000,
    target_yield_buy_pct=3.0, target_yield_now_pct=3.5,
    target_yield_portfolio_pct=4.0,
)

EXPECTED_HEADERS = [
    "銘柄コード", "銘柄名", "株主番号", "期限", "配達待ち",
    "ステータス", "申込書到着日", "優待品到着日", "",
]


def _today():
    return datetime.now(JST).date()


def _in(days):
    """ISO date `days` from today (negative = already past)."""
    return (_today() + timedelta(days=days)).isoformat()


def _seed_target(db, code="1001", name="優待銘柄"):
    seed_stock_holding(db, code=code, name=name, benefit=5000)


def _set_memo(client, code, **fields):
    r = client.put(f"/api/v1/benefit-memos/{code}", json=fields)
    assert r.status_code == 200, r.text


def _set_alert_days(client, days):
    r = client.put(
        "/api/v1/settings", json={**KPI_PAYLOAD, SETTING_KEY: days})
    assert r.status_code == 200, r.text


def _rows_html(client, **params):
    r = client.get("/benefit-memos/rows", params=params)
    assert r.status_code == 200, r.text
    return r.text


def _row_for(html, code):
    """行フラグメントから code の <tr> だけを取り出す。"""
    for row in re.findall(r"<tr>.*?</tr>", html, flags=re.S):
        if f"quote/{code}" in row or f">{code}<" in row:
            return row
    raise AssertionError(f"code={code} の行がありません: {html[:400]}")


def _codes_in(html):
    return re.findall(r"quote/(\d{4})", html)


def _table_headers(page):
    m = re.search(
        r'<table id="benefit-memos".*?<thead>(.*?)</thead>',
        page, flags=re.S)
    assert m, "優待メモの表が見つかりません"
    return [re.sub(r"<[^>]+>", "", th).strip()
            for th in re.findall(r"<th[^>]*>(.*?)</th>", m.group(1))]


def _attention_tag_with(html, text):
    """text を包む .tag.attention 要素があるか。"""
    return re.search(
        r'<[^>]*class="tag attention"[^>]*>\s*%s\s*<' % re.escape(text),
        html) is not None


# ---------------------------------------------------------- 1. 列の整理

def test_page_headers_are_the_new_column_set(client, db):
    _seed_target(db)
    page = client.get("/benefit-memos").text
    assert _table_headers(page) == EXPECTED_HEADERS


def test_page_has_no_removed_columns(client, db):
    _seed_target(db)
    page = client.get("/benefit-memos").text
    headers = _table_headers(page)
    for removed in ("優待", "期限2", "申込書到着日2", "優待品到着日2"):
        assert removed not in headers, removed


def test_rows_fragment_has_one_date_cell_per_kind(client, db):
    # 2回分とも値があるときでも、行に出る日付セルは
    # 期限・申込書到着日・優待品到着日の3つだけ（表示する回ぶん）。
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(10), deadline_2=_in(40),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-70),
    )
    row = _row_for(_rows_html(client), "1001")
    cells = re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)
    # 銘柄コード／銘柄名／株主番号／期限／配達待ち／ステータス／
    # 申込書到着日／優待品到着日／操作 の9セル。
    assert len(cells) == 9, cells


def test_data_still_holds_both_rounds_via_api(client, db):
    # 表から列が消えても、データ（API）は2回分を持つまま。
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(10), deadline_2=_in(40),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-70),
    )
    rows = client.get("/api/v1/benefit-memos").json()
    row = {r["code"]: r for r in rows}["1001"]
    assert row["deadline_1"] == _in(10)
    assert row["deadline_2"] == _in(40)
    assert row["form_arrival_2"] == _in(-90)
    assert row["item_arrival_2"] == _in(-70)


def test_editor_still_carries_both_rounds(client, db):
    # もう一方の回は編集ダイアログで扱う: ページ埋め込みの編集
    # データに両方の回の値が残っていること。
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(10), deadline_2=_in(40),
        form_arrival_2=_in(-90), item_arrival_2=_in(-70),
    )
    page = client.get("/benefit-memos").text
    for value in (_in(10), _in(40), _in(-90), _in(-70)):
        assert value in page, value
    assert "期限2" in page  # 編集ダイアログ側の項目として残る


# ------------------------------------------------- 2. 表示する回の選択

def test_display_round_both_future_picks_nearer_deadline(client, db):
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(60), deadline_2=_in(10),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-70),
    )
    row = _row_for(_rows_html(client), "1001")
    # 表示する回は2回目: その回の3日付だけが出る。
    assert _in(10) in row and _in(-90) in row and _in(-70) in row
    assert _in(60) not in row
    assert _in(-100) not in row and _in(-80) not in row


def test_display_round_both_future_picks_first_when_nearer(client, db):
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(10), deadline_2=_in(60),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-70),
    )
    row = _row_for(_rows_html(client), "1001")
    assert _in(10) in row and _in(-100) in row and _in(-80) in row
    assert _in(60) not in row
    assert _in(-90) not in row and _in(-70) not in row


def test_display_round_past_and_future_picks_future(client, db):
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(-5), deadline_2=_in(20),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-70),
    )
    row = _row_for(_rows_html(client), "1001")
    assert _in(20) in row and _in(-90) in row
    assert _in(-5) not in row and _in(-100) not in row


def test_display_round_both_past_picks_later_deadline(client, db):
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(-30), deadline_2=_in(-5),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-70),
    )
    row = _row_for(_rows_html(client), "1001")
    assert _in(-5) in row and _in(-90) in row and _in(-70) in row
    assert _in(-30) not in row and _in(-100) not in row


def test_display_round_only_second_has_deadline(client, db):
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_2=_in(20),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-70),
    )
    row = _row_for(_rows_html(client), "1001")
    assert _in(20) in row and _in(-90) in row and _in(-70) in row
    assert _in(-100) not in row and _in(-80) not in row


def test_display_round_only_first_has_deadline(client, db):
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(20),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-70),
    )
    row = _row_for(_rows_html(client), "1001")
    assert _in(20) in row and _in(-100) in row and _in(-80) in row
    assert _in(-90) not in row and _in(-70) not in row


def test_display_round_auto_delivery_picks_later_item_arrival(client, db):
    # 期限が無い自動配送型: 優待品到着日が入っている遅い方の回。
    _seed_target(db)
    _set_memo(
        client, "1001",
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-80), item_arrival_2=_in(-20),
    )
    row = _row_for(_rows_html(client), "1001")
    assert _in(-20) in row and _in(-90) in row
    assert _in(-80) not in row and _in(-100) not in row


def test_display_round_auto_delivery_only_second_item(client, db):
    _seed_target(db)
    _set_memo(
        client, "1001",
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_2=_in(-20),
    )
    row = _row_for(_rows_html(client), "1001")
    assert _in(-20) in row and _in(-90) in row
    assert _in(-100) not in row


def test_display_round_auto_delivery_only_first_item(client, db):
    _seed_target(db)
    _set_memo(
        client, "1001",
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
        item_arrival_1=_in(-20),
    )
    row = _row_for(_rows_html(client), "1001")
    assert _in(-20) in row and _in(-100) in row
    assert _in(-90) not in row


def test_display_round_no_dates_shows_empty_cells(client, db):
    _seed_target(db)
    _set_memo(client, "1001", status="カタログ選び")
    row = _row_for(_rows_html(client), "1001")
    assert "カタログ選び" in row
    date_cells = re.findall(r'<td class="date">(.*?)</td>', row)
    assert date_cells == ["", "", ""], date_cells


def test_display_round_applies_on_page_body(client, db):
    # ページ本体の表も同じ表示する回で描かれる（フラグメントだけ
    # でなく初期表示も）。
    _seed_target(db)
    _set_memo(
        client, "1001",
        deadline_1=_in(60), deadline_2=_in(10),
        form_arrival_1=_in(-100), form_arrival_2=_in(-90),
    )
    page = client.get("/benefit-memos").text
    tbody = page.split('<tbody id="benefit-memos-tbody">')[1]
    tbody = tbody.split("</tbody>")[0]
    row = _row_for(tbody, "1001")
    assert _in(10) in row and _in(-90) in row
    assert _in(60) not in row and _in(-100) not in row


# ------------------------------------------- 3. フィルタ「配達待ちのみ」

def _seed_waiting_matrix(db, client):
    _seed_target(db, code="1001", name="配達待ち銘柄")
    _set_memo(client, "1001", delivery_waiting=True, status="申込済み")
    _seed_target(db, code="1002", name="通常銘柄")
    _set_memo(client, "1002", delivery_waiting=False, status="カタログ選び")
    _seed_target(db, code="1003", name="配達待ち銘柄2")
    _set_memo(client, "1003", delivery_waiting=True)


def test_filter_waiting_only_returns_waiting_rows(client, db):
    _seed_waiting_matrix(db, client)
    html = _rows_html(client, waiting="1")
    assert _codes_in(html) == ["1001", "1003"]


def test_filter_absent_returns_all_rows(client, db):
    _seed_waiting_matrix(db, client)
    assert _codes_in(_rows_html(client)) == ["1001", "1002", "1003"]
    assert _codes_in(_rows_html(client, waiting="")) == [
        "1001", "1002", "1003"]


def test_filter_waiting_combines_with_sort(client, db):
    _seed_waiting_matrix(db, client)
    html = _rows_html(client, waiting="1", sort="code", dir="desc")
    assert _codes_in(html) == ["1003", "1001"]


def test_page_has_waiting_filter_control(client, db):
    _seed_target(db)
    page = client.get("/benefit-memos").text
    assert "配達待ちのみ" in page
    # フィルタはチェックボックスで切り替え、変更で /benefit-memos/rows
    # を waiting パラメタ付きで取得して差し替える（部分更新）。
    assert re.search(
        r'<input[^>]*type="checkbox"[^>]*>', page) is not None
    assert "/benefit-memos/rows" in page
    assert "waiting" in page


# ------------------------------------------------- 4. 期限の注意タグ

def test_deadline_tag_when_displayed_deadline_within_days(client, db):
    _seed_target(db)
    _set_memo(client, "1001", deadline_1=_in(5))
    row = _row_for(_rows_html(client), "1001")
    assert _attention_tag_with(row, _in(5)), row


def test_deadline_tag_for_expired_displayed_deadline(client, db):
    _seed_target(db)
    _set_memo(client, "1001", deadline_1=_in(-3))
    row = _row_for(_rows_html(client), "1001")
    assert _attention_tag_with(row, _in(-3)), row


def test_deadline_tag_at_exact_threshold(client, db):
    # 既定の設定は30日: 残り30日は「以内」でタグが付く。
    _seed_target(db)
    _set_memo(client, "1001", deadline_1=_in(30))
    row = _row_for(_rows_html(client), "1001")
    assert _attention_tag_with(row, _in(30)), row


def test_no_deadline_tag_beyond_threshold(client, db):
    _seed_target(db)
    _set_memo(client, "1001", deadline_1=_in(31))
    row = _row_for(_rows_html(client), "1001")
    assert _in(31) in row
    assert "tag attention" not in row, row


def test_deadline_tag_follows_setting(client, db):
    _seed_target(db)
    _set_memo(client, "1001", deadline_1=_in(10))
    _set_alert_days(client, 7)
    row = _row_for(_rows_html(client), "1001")
    assert "tag attention" not in row, row
    _set_alert_days(client, 10)
    row = _row_for(_rows_html(client), "1001")
    assert _attention_tag_with(row, _in(10)), row


def test_no_tag_when_only_hidden_round_is_near(client, db):
    # 表示する回は今日以降で最も近い期限（+60日）の回。もう一方の
    # 回の期限は過ぎているが、表示していない回の期限では付けない。
    _seed_target(db)
    _set_memo(
        client, "1001", deadline_1=_in(60), deadline_2=_in(-3))
    row = _row_for(_rows_html(client), "1001")
    assert _in(60) in row
    assert "tag attention" not in row, row


def test_no_tag_for_auto_delivery_without_deadline(client, db):
    _seed_target(db)
    _set_memo(client, "1001", item_arrival_1=_in(-20))
    row = _row_for(_rows_html(client), "1001")
    assert "tag attention" not in row, row


def test_deadline_tag_on_page_body(client, db):
    _seed_target(db)
    _set_memo(client, "1001", deadline_1=_in(5))
    page = client.get("/benefit-memos").text
    tbody = page.split('<tbody id="benefit-memos-tbody">')[1]
    tbody = tbody.split("</tbody>")[0]
    row = _row_for(tbody, "1001")
    assert _attention_tag_with(row, _in(5)), row
