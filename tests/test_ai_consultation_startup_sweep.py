"""起動時初期化による「回答作成中」AI相談の掃除（2026-12-09 ろじさん合意）。

仕様:
1. アプリ起動時の初期化（web/app/db.py の initialize_database、
   web/app/main.py の lifespan から呼ばれる）を実行した後、
   ai_consultations の status='running' の行はすべて
   status='failed' になる。
2. その際 error には利用者向けの理由として
   「サーバーの再起動により中断されました」が入る。
3. answer と elapsed_seconds は NULL のまま（不明な値を捏造しない）。
   running 行に残っていた値も掃除で NULL に戻る。
4. 既に succeeded / failed の行は一切変わらない（error や answer が
   上書きされない）。
5. 作成時刻の新旧によらず、running の行はすべて対象（起動直後は
   自プロセスの実行中ジョブは存在しないため）。
6. 冪等であること: 2回実行しても2回目は何も変わらない。
7. 掃除で1件以上閉じたら、閉じた件数を含む WARNING レベルの
   ログレコードが起動時に出る。0件のときはその警告を出さない。
8. ログや error に回答本文・文脈・APIキーを含めない。

検証の置き方:
- 掃除そのものは initialize_database を直接呼んで検証する
  （接点は仕様でこの関数に定められている）。
- ログ（7）は lifespan 経由の起動で検証する。lifespan は
  initialize_database を呼ぶため、警告を initialize_database 内で
  出す実装でも lifespan 側で出す実装でも観測できる。警告の観測は
  標準 logging（caplog）／app_logs テーブル／標準出力 JSON の
  3経路のいずれかで WARNING レベルと件数が確認できればよい。
- 相談レコードは DB へ直接投入して状態を固定する（実行の非同期や
  実時刻・実ネットワークには依存しない。作成時刻も固定値を使う）。

Red の確認（想定）: 現行の initialize_database は相談の掃除を
行わないため、running 行の確定・冪等性（確定後の不変）・警告ログ・
lifespan 経由の確定のテストが失敗する想定。0件時の無警告テストは
現行でも満たすガードとして残す。
"""

import json
import logging
import re
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app import main
from app.db import initialize_database

ERROR_TEXT = "サーバーの再起動により中断されました"

ANSWER_MARKER = "掃除テスト回答本文マーカー"
CONTEXT_MARKER = "掃除テスト文脈マーカー"
SKILL_MARKER = "掃除テストスキル本文マーカー"
REQUEST_MARKER = "掃除テスト要望マーカー"
API_KEY_MARKER = "掃除テストAPIキーマーカー"
SECRET_MARKERS = (
    ANSWER_MARKER,
    CONTEXT_MARKER,
    SKILL_MARKER,
    REQUEST_MARKER,
    API_KEY_MARKER,
)

# 作成時刻は固定値で固定する（実時刻に依存しない）。
OLD_AT = datetime(2020, 1, 1, 0, 0, tzinfo=timezone.utc)
MID_AT = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
NEW_AT = datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc)


def _insert(db, status, *, code="9999", created_at=MID_AT, answer=None,
            elapsed=None, error=None, context=None, skill_name="掃除スキル",
            connection_id=None):
    row = db.execute(
        "INSERT INTO ai_consultations(code, skill_name, skill_markdown,"
        " connection_id, context, request, answer, elapsed_seconds,"
        " status, error, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (code, skill_name, SKILL_MARKER, connection_id, context,
         REQUEST_MARKER, answer, elapsed, status, error, created_at),
    ).fetchone()
    db.commit()
    return row["id"]


def _row(db, consultation_id):
    return db.execute(
        "SELECT * FROM ai_consultations WHERE id = %s",
        (consultation_id,),
    ).fetchone()


def _snapshot(db):
    """全相談行の利用者可視フィールドのスナップショット（冪等性比較用）。"""
    return [
        (r["id"], r["status"], r["error"], r["answer"],
         r["elapsed_seconds"], r["created_at"], r["code"])
        for r in db.execute(
            "SELECT * FROM ai_consultations ORDER BY id"
        ).fetchall()
    ]


def _run_startup():
    """lifespan 経由の起動を1回行う（既存の stale run テストと同形）。"""
    with TestClient(main.app) as client:
        assert client.get("/healthz").status_code == 200


def _warning_texts(db, caplog, stdout):
    """WARNING レベルのログを3経路（標準 logging／app_logs／標準出力
    JSON）から集め、本文＋属性を文字列化して返す。"""
    texts = []
    for record in caplog.records:
        if record.levelno >= logging.WARNING:
            texts.append(record.getMessage())
    for row in db.execute("SELECT * FROM app_logs").fetchall():
        if str(row["severity"]).upper() in ("WARNING", "WARN"):
            texts.append(
                str(row["body"]) + " "
                + json.dumps(row["attributes"], ensure_ascii=False,
                             default=str)
            )
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if str(rec.get("severity_text", "")).upper() in ("WARNING", "WARN"):
            texts.append(
                str(rec.get("body", "")) + " "
                + json.dumps(rec.get("attributes", {}),
                             ensure_ascii=False, default=str)
            )
    return texts


def _contains_count(texts, count):
    pattern = rf"(?<!\d){count}(?!\d)"
    return any(re.search(pattern, text) for text in texts)


def _all_log_dump(db, caplog, stdout):
    """漏洩確認用に、レベルを問わず全ログ経路を文字列化する。"""
    parts = [record.getMessage() for record in caplog.records]
    for row in db.execute("SELECT * FROM app_logs").fetchall():
        parts.append(str(row["body"]))
        parts.append(json.dumps(row["attributes"], ensure_ascii=False,
                                default=str))
    parts.append(stdout)
    return "\n".join(parts)


# ------------------------------------------------------------ 掃除の本体


def test_running_consultation_is_closed_as_failed_at_startup(db):
    cid = _insert(db, "running", context=CONTEXT_MARKER)
    initialize_database(db)
    row = _row(db, cid)
    assert row["status"] == "failed", row["status"]
    assert row["error"] == ERROR_TEXT, row["error"]
    assert row["answer"] is None, row["answer"]
    assert row["elapsed_seconds"] is None, row["elapsed_seconds"]


def test_all_running_consultations_are_closed_regardless_of_age(db):
    ids = [
        _insert(db, "running", code="1111", created_at=OLD_AT),
        _insert(db, "running", code="2222", created_at=MID_AT),
        _insert(db, "running", code="3333", created_at=NEW_AT),
    ]
    initialize_database(db)
    for cid in ids:
        row = _row(db, cid)
        assert row["status"] == "failed", (cid, row["status"])
        assert row["error"] == ERROR_TEXT, (cid, row["error"])
        assert row["answer"] is None
        assert row["elapsed_seconds"] is None


def test_finished_consultations_are_not_touched(db):
    succeeded_id = _insert(
        db, "succeeded", answer="既存の回答", elapsed=12.5, error=None)
    failed_id = _insert(
        db, "failed", answer=None, elapsed=3.25, error="既存の失敗理由")
    running_id = _insert(db, "running")
    before = {row[0]: row for row in _snapshot(db)}
    initialize_database(db)
    after = {row[0]: row for row in _snapshot(db)}
    assert after[succeeded_id] == before[succeeded_id], (
        "succeeded の行が書き換わりました")
    assert after[failed_id] == before[failed_id], (
        "failed の行が書き換わりました")
    assert after[running_id][1] == "failed"  # 対照: running は閉じる


def test_running_with_stale_answer_and_elapsed_is_cleared(db):
    cid = _insert(db, "running", answer=ANSWER_MARKER, elapsed=99.9)
    initialize_database(db)
    row = _row(db, cid)
    assert row["status"] == "failed", row["status"]
    assert row["error"] == ERROR_TEXT, row["error"]
    assert row["answer"] is None, "不明な回答を残してはいけません"
    assert row["elapsed_seconds"] is None, "不明な所要時間を捏造してはいけません"


def test_sweep_is_idempotent(db):
    _insert(db, "running", code="1111")
    _insert(db, "running", code="2222")
    _insert(db, "succeeded", answer="既存の回答", elapsed=1.5)
    initialize_database(db)
    # 冪等性の前提として、1回目で実際に閉じていることまで確認する
    # （何もしない実装が「2回とも不変」で通ってしまわないように）。
    swept = [row for row in _snapshot(db) if row[6] in ("1111", "2222")]
    assert all(row[1] == "failed" and row[2] == ERROR_TEXT for row in swept), (
        f"1回目の初期化で running が閉じていません: {swept!r}")
    first = _snapshot(db)
    initialize_database(db)
    second = _snapshot(db)
    assert second == first, "2回目の初期化で状態が変わりました"
    for row in second:
        if row[1] == "failed" and row[3] is None and row[2] is not None:
            assert row[2] == ERROR_TEXT  # 理由が重複・上書きされていない


def test_startup_via_lifespan_also_sweeps_running_consultations(db):
    cid = _insert(db, "running", context=CONTEXT_MARKER)
    _run_startup()
    row = _row(db, cid)
    assert row["status"] == "failed", row["status"]
    assert row["error"] == ERROR_TEXT, row["error"]
    assert row["answer"] is None
    assert row["elapsed_seconds"] is None


# ------------------------------------------------------------ 警告ログ


def test_sweep_emits_warning_log_with_closed_count(
        db, caplog, capsys, monkeypatch):
    _insert(db, "running", code="1111")
    _insert(db, "running", code="2222")
    _insert(db, "succeeded", answer="既存の回答", elapsed=1.5)
    # stock-app ロガーは propagate=False のため caplog へ届ける
    # （test_fetch_start_time の前例）。
    monkeypatch.setattr(main.logger, "propagate", True)
    with caplog.at_level(logging.WARNING):
        _run_startup()
    out = capsys.readouterr().out
    texts = _warning_texts(db, caplog, out)
    assert texts, "掃除で閉じたのに WARNING ログが出ていません"
    assert _contains_count(texts, 2), (
        f"WARNING ログに閉じた件数（2）が含まれていません: {texts!r}")


def test_sweep_emits_no_warning_when_nothing_closed(
        db, caplog, capsys, monkeypatch):
    _insert(db, "succeeded", answer="既存の回答", elapsed=1.5)
    _insert(db, "failed", error="既存の失敗理由", elapsed=2.5)
    monkeypatch.setattr(main.logger, "propagate", True)
    with caplog.at_level(logging.WARNING):
        _run_startup()
    out = capsys.readouterr().out
    texts = _warning_texts(db, caplog, out)
    assert texts == [], f"閉じた相談が無いのに WARNING が出ました: {texts!r}"


def test_second_startup_emits_no_warning_after_sweep(
        db, caplog, capsys, monkeypatch):
    cid = _insert(db, "running")
    initialize_database(db)  # 1回目で閉じる
    assert _row(db, cid)["status"] == "failed"
    warning_ids_before = {
        row["id"]
        for row in db.execute(
            "SELECT id, severity FROM app_logs").fetchall()
        if str(row["severity"]).upper() in ("WARNING", "WARN")
    }
    caplog.clear()
    capsys.readouterr()
    monkeypatch.setattr(main.logger, "propagate", True)
    with caplog.at_level(logging.WARNING):
        initialize_database(db)  # 2回目: 閉じるものは無い
    capsys.readouterr()
    stdlib_warnings = [
        record.getMessage() for record in caplog.records
        if record.levelno >= logging.WARNING
    ]
    assert stdlib_warnings == [], (
        f"2回目の初期化で WARNING が出ました: {stdlib_warnings!r}")
    assert _row(db, cid)["status"] == "failed"
    assert _row(db, cid)["error"] == ERROR_TEXT
    warning_count_after = db.execute(
        "SELECT count(*) AS n FROM app_logs"
        " WHERE severity IN ('WARNING', 'WARN')").fetchone()["n"]
    assert warning_count_after == len(warning_ids_before), (
        "2回目の初期化で WARNING の app_logs が増えました")


# ------------------------------------------------------------ 漏洩しないこと


def test_sweep_log_and_error_do_not_contain_sensitive_content(
        db, caplog, capsys, monkeypatch):
    conn_row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model)"
        " VALUES ('掃除テスト接続', 'https://example.invalid/v1', %s,"
        " 'fake-model-1') RETURNING id",
        (API_KEY_MARKER,),
    ).fetchone()
    db.commit()
    cid = _insert(
        db, "running", context=CONTEXT_MARKER, answer=ANSWER_MARKER,
        connection_id=conn_row["id"])
    monkeypatch.setattr(main.logger, "propagate", True)
    with caplog.at_level(logging.DEBUG):
        _run_startup()
    out = capsys.readouterr().out
    row = _row(db, cid)
    assert row["status"] == "failed", row["status"]
    assert row["error"] == ERROR_TEXT, row["error"]
    for marker in SECRET_MARKERS:
        assert marker not in (row["error"] or ""), (
            "error に機微な内容が含まれています")
    dump = _all_log_dump(db, caplog, out)
    for marker in SECRET_MARKERS:
        assert marker not in dump, f"ログに機微な内容が含まれています: {marker}"
