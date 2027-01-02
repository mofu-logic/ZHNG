"""Issue #1035: 保有株のニュースの取得操作をデータ更新画面へ移す。

仕様:
- 説明文・「使用するAI」選択・「保有株のニュースを取得する」
  ボタンはデータ更新画面（/data）の「保有株のニュース」節に置く。
  文言は現行のまま。
- サマリーには見出しと「前回の実行」以降の結果表示だけを残し、
  取得ボタン・AI選択・説明文を置かない。
- 実行中はデータ更新画面でボタンとAI選択が操作できず、実行中
  表示と進捗が出る。サマリー側も実行中であることが分かる。
- 未実行・失敗時も両画面の表示が破綻しない。
"""
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup

from conftest import seed_settings

JST = timezone(timedelta(hours=9))
DESCRIPTION = (
    "所有銘柄の公式IRで直近1日（今日と前日）に発表された、"
    "インパクトのある発表を表示します。"
    "モデルを起動してから取得ボタンを押してください。")


def _seed_connection(db, name="接続A", model="model-a",
                     tools_enabled=True):
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES (%s, 'http://model.invalid/v1', NULL,"
        " %s, %s) RETURNING id",
        (name, model, tools_enabled),
    ).fetchone()
    db.commit()
    return row["id"]


def _insert_run(db, status, started, finished, done, total,
                error=None):
    row = db.execute(
        "INSERT INTO ai_ir_check_runs(status, started_at, finished_at,"
        " done_count, total_count, error)"
        " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (status, started, finished, done, total, error),
    ).fetchone()
    db.commit()
    return row["id"]


def _section(page_html, heading_text):
    soup = BeautifulSoup(page_html, "html.parser")
    heading = next(
        (h for h in soup.find_all("h2")
         if h.get_text(strip=True) == heading_text), None)
    assert heading is not None, f"節「{heading_text}」がありません"
    parts = []
    for sibling in heading.find_next_siblings():
        if sibling.name == "h2":
            break
        parts.append(str(sibling))
    return "".join(parts)


def test_data_page_has_ir_controls_and_description(client, db):
    seed_settings(db)
    _seed_connection(db)
    page = client.get("/data").text
    section = _section(page, "保有株のニュース")
    assert DESCRIPTION in section
    assert "使用するAI" in section
    assert "保有株のニュースを取得する" in section
    assert "接続A（model-a）" in section
    # 既存の節構成の中に置く（優待情報取得の後、データ取得結果の前）
    assert page.index("AIでの優待情報取得") < page.index(
        "保有株のニュース")
    assert page.index("保有株のニュース") < page.index("データ取得結果")


def test_summary_has_no_ir_controls_but_keeps_results(client, db):
    seed_settings(db)
    _seed_connection(db)
    run_id = _insert_run(
        db, "succeeded",
        datetime(2026, 12, 31, 3, 0, tzinfo=JST),
        datetime(2026, 12, 31, 3, 48, tzinfo=JST), done=65, total=65)
    db.execute(
        "INSERT INTO ai_ir_check_items(run_id, code, name, impact,"
        " summary, content) VALUES (%s, '1111', 'テスト電気', '中',"
        " '増配の発表', '配当を増額した。')", (run_id,))
    db.commit()
    page = client.get("/summary").text
    section = _section(page, "保有株のニュース")
    assert DESCRIPTION not in page
    assert "保有株のニュースを取得する" not in page
    assert 'id="ir-check-btn"' not in page
    assert 'id="ir-check-connection"' not in page
    assert "前回の実行：2026/12/31 03:48（65／65銘柄）" in section
    assert "増配の発表" in section


def test_summary_unexecuted_shows_empty_state_without_controls(
        client, db):
    seed_settings(db)
    page = client.get("/summary").text
    section = _section(page, "保有株のニュース")
    assert "保有株のニュースの取得はまだ実行されていません。" in section
    assert "保有株のニュースを取得する" not in page


def test_running_disables_controls_on_data_and_shows_on_summary(
        client, db):
    seed_settings(db)
    _seed_connection(db)
    _insert_run(
        db, "succeeded",
        datetime(2026, 12, 31, 3, 0, tzinfo=JST),
        datetime(2026, 12, 31, 3, 48, tzinfo=JST), done=65, total=65)
    _insert_run(
        db, "running",
        datetime(2027, 1, 2, 9, 0, tzinfo=JST), None, done=3, total=65)
    data_section = _section(client.get("/data").text, "保有株のニュース")
    soup = BeautifulSoup(data_section, "html.parser")
    button = soup.find("button", id="ir-check-btn")
    select = soup.find("select", id="ir-check-connection")
    assert button is not None and button.has_attr("disabled")
    assert select is not None and select.has_attr("disabled")
    assert "保有株のニュースを取得中です" in data_section
    assert "3／65銘柄 完了" in data_section

    summary_section = _section(
        client.get("/summary").text, "保有株のニュース")
    assert "前回の実行：2026/12/31 03:48（65／65銘柄）" in summary_section
    assert "保有株のニュースを取得中です" in summary_section
    assert "3／65銘柄 完了" in summary_section
    assert "保有株のニュースを取得する" not in summary_section


def test_failed_run_error_visible_on_both_pages(client, db):
    seed_settings(db)
    _seed_connection(db)
    _insert_run(
        db, "failed",
        datetime(2027, 1, 2, 9, 0, tzinfo=JST),
        datetime(2027, 1, 2, 9, 5, tzinfo=JST), done=0, total=65,
        error="保有株のニュースを取得できませんでした（テスト）")
    data_section = _section(client.get("/data").text, "保有株のニュース")
    assert "保有株のニュースを取得できませんでした（テスト）" \
        in data_section
    summary_section = _section(
        client.get("/summary").text, "保有株のニュース")
    assert "保有株のニュースを取得できませんでした（テスト）" \
        in summary_section
