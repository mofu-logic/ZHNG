"""AI相談の応答変換と画面用データ（Issue #420 で分割）。

相談レコードの API 応答変換と、銘柄詳細・相談ページに渡す
表示用データの組み立てを置く。実行は持たない。
"""
from datetime import datetime, timezone

from app.core.ai_settings import (
    parse_skill_frontmatter,
    request_template_out,
    sampling_params,
)


STATUS_LABELS = {
    "running": "回答作成中",
    "succeeded": "完了",
    "failed": "失敗",
    "cancelled": "取消",
}

# フェーズ分離（Issue #407）の実行中の段階表示。
PHASE_LABELS = {
    "planning": "計画中",
    "collecting": "収集中",
    "calculating": "計算中",
    "writing": "執筆中",
}


def consultation_out(row):
    created = row["created_at"]
    return {
        "id": row["id"],
        "created_at": created.isoformat() if created else None,
        "code": row["code"],
        "skill_id": row["skill_id"],
        "skill_name": row["skill_name"],
        "skill_markdown": row["skill_markdown"],
        "connection_id": row["connection_id"],
        "connection_name": row["connection_name"],
        "model": row["model"],
        "context": row["context"],
        "request": row["request"],
        "answer": row["answer"],
        "elapsed_seconds": row["elapsed_seconds"],
        "status": row["status"],
        "tool_calls_count": row.get("tool_calls_count") or 0,
        "phase_separation_enabled": bool(
            row.get("phase_separation_enabled")),
        "current_phase": row.get("current_phase"),
        "plan_text": row.get("plan_text"),
        "collection_text": row.get("collection_text"),
        "calculation_text": row.get("calculation_text"),
        **sampling_params(row),
        "error": row["error"],
        "failure_reason": row["error"],
    }


def format_elapsed_clock(total_seconds):
    """経過秒を「m:ss」（1時間以上は「h:mm:ss」）にする。"""
    seconds = max(0, int(total_seconds))
    sec = seconds % 60
    minutes = (seconds // 60) % 60
    hours = seconds // 3600
    if hours:
        return f"{hours}:{minutes:02d}:{sec:02d}"
    return f"{minutes}:{sec:02d}"


def _display_row(row):
    d = dict(row)
    created = row["created_at"]
    d["created_at_text"] = (
        created.strftime("%Y-%m-%d %H:%M") if created else "―")
    d["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
    if row["status"] == "running" and row.get(
            "phase_separation_enabled"):
        d["status_label"] = PHASE_LABELS.get(
            row.get("current_phase"), d["status_label"])
    # 実行中表示（スピナー＋経過時間）の初期値と開始時刻。
    # カウントアップは画面側の共通スクリプトが引き継ぐ。
    if created is not None:
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        d["started_epoch_ms"] = int(created.timestamp() * 1000)
        d["elapsed_clock_text"] = format_elapsed_clock(
            (datetime.now(timezone.utc) - created).total_seconds())
    else:
        d["started_epoch_ms"] = None
        d["elapsed_clock_text"] = format_elapsed_clock(0)
    elapsed = row["elapsed_seconds"]
    d["elapsed_text"] = f"{elapsed:.1f}秒" if elapsed is not None else "―"
    try:
        d["tool_calls_count"] = row["tool_calls_count"] or 0
    except Exception:
        d["tool_calls_count"] = 0
    return d


def load_ai_section(conn, code):
    """銘柄詳細画面のAI相談の節に渡すデータ。"""
    connections = [
        dict(r) for r in conn.execute(
            "SELECT id, name, model FROM ai_connections ORDER BY id"
        ).fetchall()
    ]
    skills = []
    for r in conn.execute(
            "SELECT * FROM ai_skills ORDER BY id").fetchall():
        name, description = parse_skill_frontmatter(r["markdown"])
        skills.append(
            {"id": r["id"], "name": name, "description": description})
    request_templates = [
        request_template_out(r) for r in conn.execute(
            "SELECT * FROM ai_request_templates ORDER BY id"
        ).fetchall()
    ]
    consultations = [
        _display_row(r) for r in conn.execute(
            "SELECT * FROM ai_consultations WHERE code = %s"
            " ORDER BY id DESC", (code,),
        ).fetchall()
    ]
    return dict(
        ai_connections=connections, ai_skills=skills,
        ai_request_templates=request_templates,
        ai_consultations=consultations,
        ai_has_running=any(
            c["status"] == "running" for c in consultations),
    )


def load_consultation_display(conn, consultation_id):
    row = conn.execute(
        "SELECT * FROM ai_consultations WHERE id = %s",
        (consultation_id,),
    ).fetchone()
    if row is None:
        return None
    stock = conn.execute(
        "SELECT name FROM stocks WHERE code = %s", (row["code"],),
    ).fetchone()
    d = _display_row(row)
    d["stock_name"] = stock["name"] if stock else row["code"]
    return d
