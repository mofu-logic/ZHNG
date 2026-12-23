"""保有株のニュースのルート（/api/v1/ir-checks、Issue #359・#663）。

開始は実行レコードを作って即座に返し、実行は BackgroundTasks で
非同期に行う（AI相談・株価取得と同じ仕組み）。進捗と結果は
latest で引く。開始できない理由は detail でそのまま返す
（納得できて対処が分かる文言は core 側が持つ）。
使用するAIは connection_id でその実行だけ指定でき、省略時は
現行の自動選択になる（ボディなしの従来の呼び方も受ける）。
"""
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from app.core.ai_ir_check import (
    IrCheckError,
    latest_ir_check,
    run_ir_check,
    start_ir_check,
)
from app.db import db

router = APIRouter()


class IrCheckIn(BaseModel):
    connection_id: int | None = None


def _run_out(latest):
    if latest is None:
        return {"status": "never_run", "items": [], "failures": []}
    return {
        "id": latest["id"],
        "status": latest["status"],
        "error": latest["error"],
        "total_count": latest["total_count"],
        "done_count": latest["done_count"],
        "started_at_text": latest["started_at_text"],
        "items": [
            {key: item[key] for key in (
                "code", "name", "impact", "summary", "content",
                "pdf_url")}
            for item in latest["items"]
        ],
        "failures": [
            {key: item[key] for key in ("code", "name", "error")}
            for item in latest["failures"]
        ],
    }


@router.post("/api/v1/ir-checks", status_code=201, tags=["ir-checks"])
def api_ir_checks_create(
        background: BackgroundTasks, payload: IrCheckIn | None = None):
    with db() as conn:
        try:
            run = start_ir_check(
                conn,
                connection_id=payload.connection_id if payload else None,
            )
        except IrCheckError as e:
            raise HTTPException(status_code=409, detail=str(e))
    background.add_task(run_ir_check, run["id"])
    return {"id": run["id"], "status": run["status"]}


@router.get("/api/v1/ir-checks/latest", tags=["ir-checks"])
def api_ir_checks_latest():
    with db() as conn:
        return _run_out(latest_ir_check(conn))
