"""AIスクリーニング直近1回分の保存（Issue #769）。

点数と理由は直近の1回だけをDBに残す。実行は単一行
（ai_screening_latest_run、id=1固定）、銘柄ごとの結果は
ai_screening_latest_items に銘柄コードで1行ずつ持つ。次回実行の
開始時に前回分を置き換え、銘柄ごとの完了のたびに保存するため、
再読み込み・別タブ・サーバ再起動をまたいで完了済み分が残る。

実行中の進捗確認と停止はメモリ上の実行（core.ai_screening）が
担い、ここは保存と復元だけを持つ。要望本文・使用した接続は
保存しない（画面に出さないため）。理由本文はログに出さない。
"""
from app.db import db


def replace_latest_run(run):
    """前回分を置き換えて、新しい実行を直近1回として保存する。"""
    with db() as conn:
        conn.execute("DELETE FROM ai_screening_latest_items")
        conn.execute(
            "INSERT INTO ai_screening_latest_run"
            "(id, run_id, status, error, started_epoch_ms)"
            " VALUES (1, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET"
            " run_id = EXCLUDED.run_id, status = EXCLUDED.status,"
            " error = EXCLUDED.error,"
            " started_epoch_ms = EXCLUDED.started_epoch_ms",
            (run["id"], run["status"], run["error"],
             run["started_epoch_ms"]))
        for position, item in enumerate(run["items"]):
            conn.execute(
                "INSERT INTO ai_screening_latest_items"
                "(code, position, status, score, reason)"
                " VALUES (%s, %s, %s, %s, %s)",
                (item["code"], position, item["status"],
                 item["score"], item["reason"]))
        conn.commit()


def save_item(run_id, item):
    """銘柄1件の結果を保存する。置き換え済みの実行分は書かない。"""
    with db() as conn:
        conn.execute(
            "UPDATE ai_screening_latest_items"
            " SET status = %s, score = %s, reason = %s"
            " WHERE code = %s AND EXISTS ("
            "  SELECT 1 FROM ai_screening_latest_run"
            "  WHERE id = 1 AND run_id = %s)",
            (item["status"], item["score"], item["reason"],
             item["code"], run_id))
        conn.commit()


def save_finish(run_id, status, error):
    """実行の終了状態を保存する。置き換え済みの実行分は書かない。"""
    with db() as conn:
        conn.execute(
            "UPDATE ai_screening_latest_run"
            " SET status = %s, error = %s"
            " WHERE id = 1 AND run_id = %s",
            (status, error, run_id))
        conn.commit()


def load_latest(conn=None):
    """保存済みの直近1回を公開形で返す。無ければ None。"""
    if conn is not None:
        return _load_latest(conn)
    with db() as own:
        return _load_latest(own)


def _load_latest(conn):
    run = conn.execute(
        "SELECT * FROM ai_screening_latest_run WHERE id = 1"
    ).fetchone()
    if run is None:
        return None
    items = conn.execute(
        "SELECT code, status, score, reason"
        " FROM ai_screening_latest_items ORDER BY position"
    ).fetchall()
    return {
        "id": run["run_id"],
        "status": run["status"],
        "total_count": len(items),
        "done_count": sum(
            1 for item in items
            if item["status"] in ("succeeded", "failed")),
        "current_code": None,
        "error": run["error"],
        "started_epoch_ms": run["started_epoch_ms"],
        "items": [
            {"code": item["code"], "status": item["status"],
             "score": item["score"], "reason": item["reason"],
             "started_epoch_ms": None}
            for item in items
        ],
    }


def load_run(run_id):
    """run_id が直近1回と一致すればその公開形を返す。無ければ None。"""
    latest = load_latest()
    if latest is not None and latest["id"] == run_id:
        return latest
    return None
