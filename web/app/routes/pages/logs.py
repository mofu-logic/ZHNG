"""動作ログ画面（/logs）と行フラグメント（/logs/rows）。

main.py から切り出した画面ハンドラ（Issue #441）。
"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.routes.pages.common import initial_filter
from app.settings import app_config
from app.templating import templates

router = APIRouter()


_SEVERITY_NUMBERS = {"DEBUG": 5, "INFO": 9, "WARNING": 13, "ERROR": 17}


def _log_rows(conn, severity, q):
    """条件に合う直近200件のログを表示行にして返す。

    検索条件の意味と検索範囲（全ログから条件に合う直近200件、
    発生順＝id 降順）は従来の /logs 画面全体の検索と同じ。
    ページ本体の初期表示と行フラグメント（/logs/rows）で共用する。
    """
    clauses, params = [], []
    if severity in _SEVERITY_NUMBERS:
        clauses.append("severity_number >= %s")
        params.append(_SEVERITY_NUMBERS[severity])
    if q:
        clauses.append("(body ILIKE %s OR attributes::text ILIKE %s)")
        params += [f"%{q}%", f"%{q}%"]
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM app_logs{where} ORDER BY id DESC LIMIT 200",
        params,
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        attrs = d.get("attributes") or {}
        if d.get("severity") == "WARN":
            d["severity"] = "WARNING"
        d["attrs_text"] = ", ".join(f"{k}={v}" for k, v in attrs.items())
        d["ts_text"] = r["ts"].strftime("%m-%d %H:%M:%S") if r["ts"] else ""
        out.append(d)
    return out


# 保存対象のフィルタキー（#910。全フィルタ値保持）。
_FILTER_KEYS = ("severity", "q")


@router.get("/logs", response_class=HTMLResponse)
def logs_page(request: Request):
    # URLクエリの明示指定を保存値より優先する（#910）。
    # 選択肢に無いレベルは条件なしへ落とす。
    qp = initial_filter(request, "logs", _FILTER_KEYS)
    severity = qp.get("severity") or ""
    if severity not in _SEVERITY_NUMBERS:
        severity = ""
    q = qp.get("q") or ""
    with db() as conn:
        out = _log_rows(conn, severity, q)
        log_retention_days = app_config(conn)["log_retention_days"]
    return templates.TemplateResponse(
        request,
        "logs.html",
        dict(
            rows=out,
            severity=severity,
            q=q,
            log_retention_days=log_retention_days,
        ),
    )


@router.get("/logs/rows", response_class=HTMLResponse)
def logs_rows(request: Request):
    """フィルタ条件でサーバ側（DB）を絞り込んだ行フラグメント。

    Issue #262 単位H: 条件（severity／q）をクエリで受け取り、
    表の行部分（<tr> 群）の HTML だけを返す。ログの表には
    ソートを付けない（発生順が意味を持つため）。
    """
    qp = request.query_params
    with db() as conn:
        rows = _log_rows(conn, qp.get("severity") or "", qp.get("q") or "")
    return templates.TemplateResponse(
        request, "logs_rows.html", dict(rows=rows),
    )
