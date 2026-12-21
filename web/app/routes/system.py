"""アプリ基盤の入口（静的ファイル・Swagger・リクエストログ・healthz）。

main.py から切り出した、画面でも JSON API でもない基盤系の
ハンドラと登録処理（Issue #441）。main.py は lifespan と
router の組み立てだけを持つ。
"""
import math
import os
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.db import db
from app.observability import emit_event
from app.settings import app_config

router = APIRouter()


class NoCacheStaticFiles(StaticFiles):
    """Static files that browsers must revalidate on every load.

    Without Cache-Control, a browser may keep serving a stale copy of
    app.css after a deploy (Issue #100). no-cache forces
    revalidation, and the etag StaticFiles already sends makes that
    cheap: an unchanged file answers 304 instead of the full body.
    """

    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = super().file_response(
            full_path, stat_result, scope, status_code=status_code
        )
        response.headers["Cache-Control"] = "no-cache"
        return response


def _json_safe(value):
    """検証エラー detail 内の inf/nan を JSON 化できる形にする。"""
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def install_validation_error_handler(app):
    """422 応答が inf 入力（detail の input）で壊れないようにする。

    FastAPI 既定のハンドラは detail をそのまま JSON 化するため、
    inf を弾いた検証エラー自体が直列化に失敗して 500 になる
    （#616）。detail の形は既定のまま、非有限値だけ文字列化する。
    """

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc):
        return JSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(_json_safe(exc.errors()))},
        )

    return validation_error_handler


def mount_static(app):
    # Shared stylesheet (web/app/static/app.css, DESIGN.md section 9):
    # the common CSS lives in one static file instead of an inline
    # <style> block in base.html, and pages link it at /static/app.css.
    app.mount(
        "/static",
        NoCacheStaticFiles(
            directory=os.path.join(
                os.path.dirname(os.path.dirname(__file__)), "static"
            )
        ),
        name="static",
    )


def _swagger_enabled():
    with db() as conn:
        return app_config(conn)["swagger_enabled"]


@router.get("/docs", include_in_schema=False)
def swagger_ui(request: Request):
    """Swagger UI, served only while the developer switch
    (settings: swagger_enabled) is on. /openapi.json itself stays
    available: it is the machine-readable spec for integrations."""
    if not _swagger_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    from fastapi.openapi.docs import get_swagger_ui_html

    return get_swagger_ui_html(
        openapi_url="/openapi.json", title=f"{request.app.title} - Swagger UI"
    )


@router.get("/redoc", include_in_schema=False)
def redoc_ui(request: Request):
    if not _swagger_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    from fastapi.openapi.docs import get_redoc_html

    return get_redoc_html(
        openapi_url="/openapi.json", title=f"{request.app.title} - ReDoc"
    )


def install_request_logging(app, tracer):
    """リクエストごとの span と http.request イベントを付ける。"""

    @app.middleware("http")
    async def request_logging(request: Request, call_next):
        path = request.url.path
        if path in ("/healthz", "/api/fetch-status"):
            # Health checks and the data page's polling would flood the log.
            return await call_next(request)
        start = time.perf_counter()
        with tracer.start_as_current_span(f"{request.method} {path}"):
            response = await call_next(request)
            emit_event(
                "http.request",
                method=request.method,
                path=path,
                status=response.status_code,
                duration_ms=round((time.perf_counter() - start) * 1000, 1),
            )
            return response

    return request_logging


@router.get("/healthz")
def healthz():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}
