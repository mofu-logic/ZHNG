"""証券会社のルート（/api/v1/brokers）。

routes/master.py から切り出した（Issue #441）。
"""
from fastapi import APIRouter, HTTPException

from app.db import db
from app.observability import emit_event
from app.schemas import BrokerIn, BrokerMoveIn, BrokerOut
from app.services import (
    broker_exists,
    broker_reference_counts,
    broker_reference_summary,
    create_broker,
    delete_broker,
    list_brokers,
    move_broker,
    rename_broker,
)

router = APIRouter()


def _broker_out(name, counts):
    return dict(
        name=name,
        holdings=counts["holdings"],
        buy_lots=counts["buy_lots"],
        sales=counts["sales"],
        holding_events=counts["holding_events"],
    )


def _raise_broker_not_found():
    raise HTTPException(
        status_code=404, detail="証券会社が登録されていません"
    )


def _raise_broker_duplicate():
    raise HTTPException(
        status_code=409,
        detail="この証券会社はすでに登録されています",
    )


@router.get("/api/v1/brokers", response_model=list[BrokerOut], tags=["brokers"])
def api_brokers_list():
    with db() as conn:
        rows = list_brokers(conn)
    return [_broker_out(r["name"], r["references"]) for r in rows]


@router.post("/api/v1/brokers", status_code=201, response_model=BrokerOut, tags=["brokers"])
def api_brokers_create(payload: BrokerIn):
    name = payload.name
    with db() as conn:
        if broker_exists(conn, name):
            _raise_broker_duplicate()
        create_broker(conn, name)
        conn.commit()
        counts = broker_reference_counts(conn, name)
    emit_event("broker.added", name=name)
    return _broker_out(name, counts)


@router.put("/api/v1/brokers/{name}", response_model=BrokerOut, tags=["brokers"])
def api_brokers_rename(name: str, payload: BrokerIn):
    new_name = payload.name
    with db() as conn:
        if not broker_exists(conn, name):
            _raise_broker_not_found()
        if new_name != name and broker_exists(conn, new_name):
            _raise_broker_duplicate()
        rename_broker(conn, name, new_name)
        conn.commit()
        counts = broker_reference_counts(conn, new_name)
    emit_event("broker.renamed", name=name, new_name=new_name)
    return _broker_out(new_name, counts)


@router.post(
    "/api/v1/brokers/{name}/move",
    response_model=list[BrokerOut], tags=["brokers"],
)
def api_brokers_move(name: str, payload: BrokerMoveIn):
    with db() as conn:
        if not move_broker(conn, name, payload.direction):
            _raise_broker_not_found()
        conn.commit()
        rows = list_brokers(conn)
    emit_event("broker.moved", name=name, direction=payload.direction)
    return [_broker_out(r["name"], r["references"]) for r in rows]


@router.delete("/api/v1/brokers/{name}", status_code=204, tags=["brokers"])
def api_brokers_delete(name: str):
    with db() as conn:
        if not broker_exists(conn, name):
            _raise_broker_not_found()
        counts = broker_reference_counts(conn, name)
        if any(counts.values()):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"証券会社「{name}」は使用中のため削除できませんでした"
                    f"（{broker_reference_summary(counts)}）"
                ),
            )
        delete_broker(conn, name)
        conn.commit()
    emit_event("broker.deleted", name=name)
    return None
