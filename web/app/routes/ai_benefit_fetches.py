"""AIでの優待情報取得のルート（/api/v1/ai-benefit-fetches、Issue #995）。

開始は実行レコードを作って即座に返し、実行は BackgroundTasks で
非同期に行う（保有株のニュースと同じ仕組み）。進捗と結果は
latest で引く。開始できない理由は detail でそのまま返す
（納得できて対処が分かる文言は core 側が持つ）。使用するAIは
connection_id でその実行だけ指定でき、省略時は自動選択になる。
"""
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from app.core.ai_benefit_fetch import (
    BenefitFetchError,
    latest_benefit_fetch,
    run_benefit_fetch,
    start_benefit_fetch,
    target_count,
)
from app.db import db

router = APIRouter()


class BenefitFetchIn(BaseModel):
    connection_id: int | None = None


def _run_out(latest, current_target_count):
    if latest is None:
        return {"status": "never_run", "items": [], "summary": {},
                "target_count": current_target_count}
    return {
        "id": latest["id"],
        "status": latest["status"],
        "error": latest["error"],
        "total_count": latest["total_count"],
        "done_count": latest["done_count"],
        "started_at_text": latest["started_at_text"],
        "summary": latest["summary"],
        "target_count": latest["target_count"],
        "items": [
            {key: item[key] for key in (
                "code", "name", "result", "filled_fields",
                "benefit_desc", "benefit_record_months",
                "benefit_official_url", "detail")}
            for item in latest["items"]
        ],
    }


@router.post(
    "/api/v1/ai-benefit-fetches", status_code=201,
    tags=["ai-benefit-fetches"])
def api_ai_benefit_fetches_create(
        background: BackgroundTasks,
        payload: BenefitFetchIn | None = None):
    with db() as conn:
        try:
            run = start_benefit_fetch(
                conn,
                connection_id=payload.connection_id if payload else None,
            )
        except BenefitFetchError as e:
            raise HTTPException(status_code=409, detail=str(e))
    background.add_task(run_benefit_fetch, run["id"])
    return {"id": run["id"], "status": run["status"]}


@router.get("/api/v1/ai-benefit-fetches/latest",
            tags=["ai-benefit-fetches"])
def api_ai_benefit_fetches_latest():
    with db() as conn:
        return _run_out(latest_benefit_fetch(conn), target_count(conn))
