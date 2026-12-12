"""設定のルート（/api/v1/settings）。

routes/master.py から切り出した（Issue #441）。
"""
from fastapi import APIRouter, HTTPException

from app import fetch_service
from app.db import db
from app.observability import configure_otlp, emit_event
from app.schemas import SettingsIn, SettingsOut
from app.settings import (
    prune_app_logs,
    settings_full_view,
    settings_log_values,
    update_settings,
)

router = APIRouter()


@router.get("/api/v1/settings", response_model=SettingsOut, tags=["settings"])
def api_settings_get():
    with db() as conn:
        view = settings_full_view(conn)
    return view


@router.put("/api/v1/settings", response_model=SettingsOut, tags=["settings"])
def api_settings_update(payload: SettingsIn):
    with db() as conn:
        # While a fetch is in progress (running, or waiting for a
        # scheduled retry), the start time must not move (Issue #236).
        # The settings form always sends every field, so only a value
        # that differs from the stored one is a change; reject the
        # whole update then, and let same-value saves through.
        if (
            fetch_service.fetch_in_progress()
            and payload.fetch_start_time
            != settings_full_view(conn)["fetch_start_time"]
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "データ取得中のため開始時刻を変更できませんでした"
                ),
            )
        before = settings_log_values(conn)
        values = update_settings(conn, **payload.model_dump())
        # A shorter retention applies immediately, not at next startup.
        prune_app_logs(conn, payload.log_retention_days)
        conn.commit()
        view = settings_full_view(conn)
    # 変更前後の値を残す（docs/screens/logs.md「記録の対象」）。
    # 従来のキー（変更後の値）は互換のためそのまま残し、
    # *_before / *_after を足す。秘密・接続先は含めない。
    emit_event(
        "settings.updated", **values,
        **{f"{key}_before": before.get(key) for key in values},
        **{f"{key}_after": values[key] for key in values},
    )
    # Toggling the OTel integration takes effect without a restart.
    configure_otlp(payload.otel_enabled, payload.otel_endpoint)
    return view
