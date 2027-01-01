"""AIスクリーニング画面（/ai-screening）と行フラグメント（Issue #667、
メニュー名は Issue #677 で改名）。

AIスクリーニング節（要望テンプレート・使用するAI・要望・実行）と
銘柄の表（保有∪購入候補）を持つ。フィルタは表の外
（ツールバー行の上のチップ形）に置き、絞り込み・並べ替えは
サーバ側で行って行フラグメントだけを差し替える（ADR-008）。
実行結果（点数・理由）は直近の1回だけ保存するため
（Issue #769）、行フラグメントは run_id が渡されればその実行、
無ければ保存済みの直近1回を重ねる。
"""
import math

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.ai_screening import get_run, latest_run
from app.core.ai_screening_table import (
    RESULT_SORT_KEYS,
    apply_run_results,
    list_screening_rows,
    screening_industries,
    sort_by_result,
)
from app.core.judgments import POLICY_PARTS, normalize_policy
from app.db import db
from app.routes.pages.common import filter_state, initial_filter, saved_sort
from app.templating import templates

router = APIRouter()

_NUMERIC_FILTER_KEYS = (
    "yield", "benefit_yield", "per", "pbr", "equity", "price",
    "market_cap",
)


def _float_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _int_or_none(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= 12 else None


# 保存対象のフィルタキー（#760。「フィルタをクリア」がある画面）。
_FILTER_KEYS = ("category", "policy", "policy_match", "industry",
                "benefit_status", "record_month") + tuple(
    f"{key}_{mm}" for key in _NUMERIC_FILTER_KEYS
    for mm in ("min", "max"))
_CATEGORY_VALUES = ("held", "candidate", "both")
_BENEFIT_VALUES = ("あり", "なし", "未設定", "廃止")


def _filters_from_query(qp):
    """クエリのフィルタ条件を list_screening_rows 用の dict にする。

    数値として解釈できない値は条件なしとして扱う（他画面と同じ）。
    """
    # 選択肢に無い保存値は条件なしへ落とす（#760）。
    filters = dict(
        category=(qp.get("category")
                  if qp.get("category") in _CATEGORY_VALUES else None),
        # 旧表記の保存フィルタ・URL も新表記に正規化する（#1017）。
        policy=[v for v in (normalize_policy(v)
                             for v in qp.getlist("policy"))
                if v in POLICY_PARTS],
        policy_match=("all" if qp.get("policy_match") == "all"
                      else "any"),
        industry=qp.get("industry") or None,
        benefit_status=(qp.get("benefit_status")
                        if qp.get("benefit_status")
                        in _BENEFIT_VALUES else None),
        record_month=_int_or_none(qp.get("record_month")),
    )
    for key in _NUMERIC_FILTER_KEYS:
        filters[f"{key}_min"] = _float_or_none(qp.get(f"{key}_min"))
        filters[f"{key}_max"] = _float_or_none(qp.get(f"{key}_max"))
    return filters


def _load_rows(conn, qp):
    sort_key = qp.get("sort") or ""
    sort_dir = qp.get("dir") or ""
    rows = list_screening_rows(
        conn, _filters_from_query(qp),
        None if sort_key in RESULT_SORT_KEYS else sort_key,
        sort_dir)
    run_id = qp.get("run_id")
    run = get_run(run_id) if run_id else latest_run(conn)
    apply_run_results(rows, run)
    if sort_key in RESULT_SORT_KEYS:
        rows = sort_by_result(rows, sort_key, sort_dir)
    return rows


@router.get("/ai-screening", response_class=HTMLResponse)
def ai_screening_page(request: Request):
    sort_key, sort_dir = saved_sort(request, "ai-screening-table")
    qp = initial_filter(request, "ai-screening-table", _FILTER_KEYS)
    filters = _filters_from_query(qp)
    with db() as conn:
        # 直近の1回を画面へ渡す（Issue #769）。実行中なら再接続
        # （進捗確認と停止）、完了後・再起動後は保存済み結果の復元。
        current = latest_run(conn)
        industries = screening_industries(conn)
        # 消えた業種の保存値は条件なしへ落とす（#760）。
        if filters["industry"] not in {v for v, _ in industries}:
            filters["industry"] = None
        active = any(v not in (None, [], "any")
                     for v in filters.values())
        rows = list_screening_rows(
            conn, filters if active else None,
            None if sort_key in RESULT_SORT_KEYS else sort_key,
            sort_dir)
        total_rows = (len(list_screening_rows(conn, None, None, None))
                      if active else len(rows))
        apply_run_results(rows, current)
        if sort_key in RESULT_SORT_KEYS:
            rows = sort_by_result(rows, sort_key, sort_dir)
        screening_templates = conn.execute(
            "SELECT * FROM ai_screening_request_templates ORDER BY id"
        ).fetchall()
        connections = conn.execute(
            "SELECT id, name, model FROM ai_connections"
            " ORDER BY sort_order, id"
        ).fetchall()
    return templates.TemplateResponse(
        request, "ai_screening.html",
        dict(rows=rows, total_rows=total_rows,
             filter_state=filter_state(qp, _FILTER_KEYS),
             industries=industries,
             screening_templates=screening_templates,
             connections=connections, latest_run=current),
    )


@router.get("/ai-screening/rows", response_class=HTMLResponse)
def ai_screening_rows(request: Request):
    """フィルタ・ソート条件で絞り込んだ行フラグメント。

    条件はクエリで受け取り、表の行部分（<tr> 群）のHTMLだけを
    返す。点数・理由は run_id の実行、無ければ保存済みの直近
    1回を重ねる（Issue #769）。
    """
    with db() as conn:
        rows = _load_rows(conn, request.query_params)
    return templates.TemplateResponse(
        request, "ai_screening_rows.html", dict(rows=rows),
    )
