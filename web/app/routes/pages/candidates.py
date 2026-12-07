"""購入候補画面（/candidates）と行フラグメント（/candidates/rows）。"""
import math

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.routes.serializers import _candidate_out
from app.services import list_candidate_rows
from app.settings import app_config
from app.templating import templates

router = APIRouter()


def _float_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _load_rows(conn, sort_key=None, sort_dir=None, filters=None):
    return [_candidate_out(r)
            for r in list_candidate_rows(conn, sort_key, sort_dir, filters)]


def _filters_from_query(qp):
    """クエリのフィルタ条件を list_candidate_rows 用の dict にする。

    数値として解釈できない指標の値は条件なしとして扱う
    （保有銘柄一覧の _float_or_none と同じ流儀）。
    """
    filters = dict(
        reached=qp.get("reached") in ("1", "true"),
        benefit=qp.get("benefit") in ("1", "true"),
        policy=qp.get("policy") or None,
        priority=qp.get("priority") or None,
    )
    for key in ("yield", "per", "pbr", "equity"):
        filters[f"{key}_min"] = _float_or_none(qp.get(f"{key}_min"))
        filters[f"{key}_max"] = _float_or_none(qp.get(f"{key}_max"))
    return filters


@router.get("/candidates", response_class=HTMLResponse)
def candidates_page(request: Request):
    with db() as conn:
        rows = _load_rows(conn)
        confirm_dialogs_enabled = app_config(conn)["confirm_dialogs_enabled"]
    editor = {
        r["code"]: dict(policy=r["policy"], memo=r["memo"],
                        target_price=r["target_price"],
                        priority=r["priority"])
        for r in rows
    }
    return templates.TemplateResponse(
        request, "candidates.html",
        dict(rows=rows, editor=editor,
             confirm_dialogs_enabled=confirm_dialogs_enabled),
    )


@router.get("/candidates/rows", response_class=HTMLResponse)
def candidates_rows(request: Request):
    """フィルタ・ソート条件でサーバ側（DB）を絞り込んだ行フラグメント。

    Issue #262 単位F: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。受け取る条件はソート（sort / dir）とフィルタ
    （reached / benefit / policy / priority と指標の上下限）。
    """
    qp = request.query_params
    with db() as conn:
        rows = _load_rows(conn, qp.get("sort") or "", qp.get("dir") or "",
                          _filters_from_query(qp))
    return templates.TemplateResponse(
        request, "candidates_rows.html", dict(rows=rows),
    )
