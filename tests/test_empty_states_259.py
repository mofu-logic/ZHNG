"""Issue #259 作業単位3: 空状態の是正.

仕様の正は Issue #259 本文の作業単位3と DESIGN.md の空状態の型:
- 文言は「〜はまだありません。」「〜がありません。」にそろえる。
- 絞り込み結果が0件のときは「選択した条件に合う〜はありません。」とする。
- 見た目は .note に統一する。

対象:
1. データ更新の表(取得履歴・日次データ・最新の取得値)に .note の空状態を足す
2. 保有株一覧に絞り込み結果0件の注記を出す(マスタの既存実装に合わせる)
3. 購入候補の空状態の文言を目録の言い回しに揃える
4. 株式イベントの空状態で注記が2つ並ぶのを1つにする
"""
import re

from conftest import seed_settings, seed_stock_holding


def _note_texts(body):
    """class に note を含む要素のテキスト一覧を返す。"""
    return re.findall(r'class="note"[^>]*>([^<]+)<', body)


def _section(body, heading, next_heading=None):
    start = body.find(heading)
    assert start != -1, f"見出しが見つかりません: {heading}"
    if next_heading is None:
        return body[start:]
    end = body.find(next_heading, start)
    assert end != -1, f"見出しが見つかりません: {next_heading}"
    return body[start:end]


def _has_note_with(body, text):
    return any(text in t for t in _note_texts(body))


# ---------------------------------------------------------------- 1. データ更新

def test_data_page_empty_states(client, db):
    seed_settings(db)
    page = client.get("/data").text

    runs = _section(page, "取得履歴", "日次データ")
    assert _has_note_with(runs, "取得履歴はまだありません。"), (
        "取得履歴が0件のとき .note の空状態"
        "「取得履歴はまだありません。」がありません"
    )

    daily = _section(page, "日次データ", "最新の取得値")
    assert _has_note_with(daily, "日次データはまだありません。"), (
        "日次データが0件のとき .note の空状態"
        "「日次データはまだありません。」がありません"
    )

    prices = _section(page, "最新の取得値")
    assert _has_note_with(prices, "最新の取得値はまだありません。"), (
        "最新の取得値が0件のとき .note の空状態"
        "「最新の取得値はまだありません。」がありません"
    )


def test_data_page_no_empty_state_when_data_present(client, db):
    # データがある表には空状態の注記を出さない。
    seed_settings(db)
    seed_stock_holding(db)  # price_points に最新の取得値ができる
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('9999', '2026-11-25', 1000)"
    )
    db.execute(
        "INSERT INTO fetch_runs(started_at, finished_at, total_count,"
        " done_count, ok_count, ng_count, note)"
        " VALUES (now(), now(), 1, 1, 1, 0, 'batch')"
    )
    db.commit()
    page = client.get("/data").text
    assert "取得履歴はまだありません。" not in page
    assert "日次データはまだありません。" not in page
    assert "最新の取得値はまだありません。" not in page


# ------------------------------------------------- 2. 保有株一覧の絞り込み0件

def test_holdings_filter_empty_note_exists_hidden(client, db):
    # マスタの既存実装 (id="mf-empty", display:none で置き、絞り込みの
    # スクリプトが表示を切り替える) に合わせる。
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/").text
    m = re.search(
        r'<div class="note" id="([^"]+)"[^>]*>'
        r"選択した条件に合う保有銘柄はありません。</div>",
        page,
    )
    assert m, (
        "保有株一覧に絞り込み結果0件の注記 "
        "「選択した条件に合う保有銘柄はありません。」(.note) がありません"
    )
    tag = m.group(0)
    assert "display:none" in tag or "display: none" in tag, (
        "絞り込み結果0件の注記は初期状態では非表示のはずです"
        "(マスタの mf-empty と同じ)"
    )
    # 絞り込みスクリプトがその要素の表示を切り替えること。
    note_id = m.group(1)
    assert f"getElementById('{note_id}')" in page or \
        f'getElementById("{note_id}")' in page, (
        f"絞り込みスクリプトが注記 #{note_id} を参照していません"
    )
    assert re.search(r"shown\s*===\s*0|shown\s*==\s*0"
                     r"|count\s*===\s*0", page), (
        "絞り込み結果が0件のときに注記を表示する条件"
        "(shown === 0 相当)がスクリプトにありません"
    )


def test_holdings_empty_note_kept(client, db):
    # 保有自体が0件のときの既存の空状態は維持する。
    seed_settings(db)
    page = client.get("/").text
    assert _has_note_with(page, "保有銘柄はまだありません。")


# ---------------------------------------------------------------- 3. 購入候補

def test_candidates_empty_state_wording(client, db):
    page = client.get("/candidates").text
    assert _has_note_with(page, "購入候補はまだありません。"), (
        "購入候補が0件のとき目録の言い回し"
        "「購入候補はまだありません。」(.note) がありません"
    )
    assert "まだ登録がありません。" not in page, (
        "目録の言い回しと違う旧文言「まだ登録がありません。」が残っています"
    )


def test_candidates_no_empty_state_when_present(client, db):
    db.execute("INSERT INTO candidates(code) VALUES ('7777')")
    db.commit()
    page = client.get("/candidates").text
    assert "購入候補はまだありません。" not in page
    assert "まだ登録がありません。" not in page


# ------------------------------------------------------------- 4. 株式イベント

def _stock_events_panel(page):
    start = page.find('id="panel-stock-events"')
    assert start != -1, "株式イベントタブのパネルが見つかりません"
    end = page.find('id="stock-event-add-overlay"', start)
    assert end != -1
    return page[start:end]


def test_stock_events_empty_state_single_note(client, db):
    page = client.get("/orders-and-stock-events").text
    panel = _stock_events_panel(page)
    assert _has_note_with(panel, "株式イベントはまだありません。")
    # パネル内の .note は「効力発生日当日の売買は…」の常設注記1つと
    # 空状態1つだけ。空状態で説明の注記がもう1つ並ばないこと。
    notes = re.findall(r'class="note"', panel)
    assert len(notes) == 2, (
        f"株式イベントの空状態で .note が {len(notes)} 個あります"
        "(常設注記1つ + 空状態1つの計2つのはずです)"
    )
