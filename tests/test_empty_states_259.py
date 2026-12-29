"""Issue #259 作業単位3: 空状態の是正.

仕様の正は Issue #259 本文の作業単位3と DESIGN.md の空状態の型:
- 文言は「〜はまだありません。」「〜がありません。」にそろえる。
- 絞り込み結果が0件のときは「選択した条件に合う〜はありません。」とする。
- 見た目は .note に統一する。

対象:
1. データ更新の表（#640 以降はデータ取得結果の表1つ。記録が無い
   項目は「記録なし」と出す）
2. 保有株一覧に絞り込み結果0件の注記を出す(マスタの既存実装に合わせる)
3. 購入候補の空状態の文言を目録の言い回しに揃える
4. 株式イベントの空状態で注記が2つ並ぶのを1つにする
"""
import re

from conftest import seed_settings, seed_stock_holding


def _note_texts(body):
    """class に note を含む要素のテキスト一覧を返す。"""
    return re.findall(r'class="note[^"]*"[^>]*>([^<]+)<', body)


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
    # #640: 記録が無い項目は正常と出さず「記録なし」と出す。
    seed_settings(db)
    page = client.get("/data").text
    assert "データ取得結果" in page
    assert "記録なし" in page


# ------------------------------------------------- 2. 保有株一覧の絞り込み0件

def test_holdings_filter_empty_note_exists_hidden(client, db):
    # マスタの既存実装 (id="mf-empty", display:none で置き、絞り込みの
    # スクリプトが表示を切り替える) に合わせる。
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/").text
    m = re.search(
        r'<div class="note[^"]*" id="([^"]+)"[^>]*>'
        r"選択した条件に合う保有銘柄はありません。</div>",
        page,
    )
    assert m, (
        "保有株一覧に絞り込み結果0件の注記 "
        "「選択した条件に合う保有銘柄はありません。」(.note) がありません"
    )
    tag = m.group(0)
    assert "is-hidden" in tag, (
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
    # 空状態注記はその場更新のため常設するが、候補があるときは
    # hidden で表示されない（#832）。
    assert 'id="cand-empty-note" hidden' in page
    assert "まだ登録がありません。" not in page


# ------------------------------------------------------------- 4. 株式イベント

def _stock_events_panel(page):
    start = page.find('id="panel-stock-events"')
    assert start != -1, "株式イベントタブのパネルが見つかりません"
    end = page.find('id="stock-event-add-dialog"', start)
    assert end != -1
    return page[start:end]


def test_stock_events_empty_state_single_note(client, db):
    page = client.get("/orders-and-stock-events").text
    panel = _stock_events_panel(page)
    assert _has_note_with(panel, "株式イベントはまだありません。")
    # パネル内の .note は「効力発生日当日の売買は…」の常設注記1つと
    # 空状態1つだけ。空状態で説明の注記がもう1つ並ばないこと。
    notes = re.findall(r'class="note[^"]*"', panel)
    assert len(notes) == 2, (
        f"株式イベントの空状態で .note が {len(notes)} 個あります"
        "(常設注記1つ + 空状態1つの計2つのはずです)"
    )
