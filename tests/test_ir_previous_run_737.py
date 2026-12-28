"""Issue #737: 「前回の実行」は前回完了した実行の完了時刻を出す。

実行中は直近の実行レコードが今回の実行になるため、現行表示では
今回の開始時刻と途中の銘柄数が「前回の実行」として出ていた。
前回として出すのは、終了済みの直近実行の完了時刻（finished_at）と
その銘柄数とする。初回実行中（終了済みが無い）は行を出さない。
"""
from datetime import datetime, timedelta, timezone

from conftest import seed_settings

JST = timezone(timedelta(hours=9))


def _insert_run(db, status, started, finished, done, total):
    db.execute(
        "INSERT INTO ai_ir_check_runs(status, started_at, finished_at,"
        " done_count, total_count) VALUES (%s, %s, %s, %s, %s)",
        (status, started, finished, done, total),
    )
    db.commit()


def test_running_shows_previous_finished_run_not_current_start(client, db):
    seed_settings(db)
    _insert_run(
        db, "succeeded",
        datetime(2026, 12, 24, 9, 0, tzinfo=JST),
        datetime(2026, 12, 24, 9, 30, tzinfo=JST), done=2, total=3)
    _insert_run(
        db, "running",
        datetime(2026, 12, 25, 12, 19, tzinfo=JST), None, done=0, total=5)
    page = client.get("/summary").text
    assert "前回の実行：2026/12/24 09:30（2／3銘柄）" in page
    assert "前回の実行：2026/12/25" not in page
    # 今回の進捗は実行中表示側に出る
    assert "0／5銘柄 完了" in page


def test_first_run_running_shows_no_previous_line(client, db):
    seed_settings(db)
    _insert_run(
        db, "running",
        datetime(2026, 12, 25, 12, 19, tzinfo=JST), None, done=0, total=5)
    page = client.get("/summary").text
    assert "前回の実行" not in page
    assert "保有株のニュースを取得中です" in page


def test_finished_run_shows_its_completion_time(client, db):
    seed_settings(db)
    _insert_run(
        db, "succeeded",
        datetime(2026, 12, 25, 12, 19, tzinfo=JST),
        datetime(2026, 12, 25, 12, 40, tzinfo=JST), done=5, total=5)
    page = client.get("/summary").text
    assert "前回の実行：2026/12/25 12:40（5／5銘柄）" in page
