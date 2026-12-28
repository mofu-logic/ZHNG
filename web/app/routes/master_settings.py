"""設定のルート（/api/v1/settings）。

routes/master.py から切り出した（Issue #441）。
"""
from fastapi import APIRouter, HTTPException

from app.core.kpi_cards import save_config
from app.db import db
from app.observability import configure_otlp, emit_event
from app.schemas import (
    KpiCardsIn,
    KpiCardsOut,
    SettingsIn,
    SettingsOut,
)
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


@router.put(
    "/api/v1/settings/kpi-cards", response_model=KpiCardsOut,
    tags=["settings"])
def api_kpi_cards_update(payload: KpiCardsIn):
    """KPIカードの表示／非表示・並び順・1行の表示項目数を保存する。

    カードは全14枚をちょうど1回ずつ含むこと（欠け・重複・未知は
    422）。保存は settings テーブルの1行で、再読み込み・別タブ・
    再起動をまたいで保持する（Issue #780）。
    """
    with db() as conn:
        try:
            config = save_config(
                conn, payload.columns,
                [c.model_dump() for c in payload.cards])
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        conn.commit()
    emit_event(
        "kpi_cards.updated", columns=config["columns"],
        visible_count=sum(1 for c in config["cards"] if c["visible"]))
    return config
