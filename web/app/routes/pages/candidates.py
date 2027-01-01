"""銘柄一覧画面の購入候補モードと行フラグメント。

保有／優待／すべてモードは dashboard.py が持ち、4モードで
1つの画面（メニュー「銘柄一覧」・タブ切り替え）として見せる
（Issue #1015）。旧 /candidates はクエリを保持して
/stocks/candidates へリダイレクトする。
"""
import math
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.config import JST
from app.core.judgments import normalize_policy
from app.core.list_columns import CANDIDATE_COLUMNS, list_view_context
from app.core.stock_list import latest_holding_price_at
from app.core.stock_list_csv import csv_text
from app.db import db
from app.fetch_scheduler import NIGHTLY_BATCH_START_TIME
from app.routes.pages.common import filter_state, initial_filter, saved_sort
from app.routes.serializers import _candidate_out
from app.services import list_candidate_rows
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


# 保存対象のフィルタキー（#760。「フィルタをクリア」がある画面）。
# benefit は旧「優待ありのみ」の保存値・URL の読み替え用に残し、
# 新しい形では保存しない（Issue #956）。
_FILTER_KEYS = ("reached", "benefit", "benefit_status", "policy",
                "priority",
                "yield_min", "yield_max", "per_min", "per_max",
                "pbr_min", "pbr_max", "equity_min", "equity_max")
_POLICY_VALUES = ("配当", "値上り", "優待", "配当・優待",
                  "値上り・配当", "値上り・優待",
                  "値上り・配当・優待")
_PRIORITY_VALUES = ("A", "B", "C")
_BENEFIT_STATUSES = ("未設定", "なし", "あり", "廃止")


def _filters_from_query(qp):
    """クエリのフィルタ条件を list_candidate_rows 用の dict にする。

    数値として解釈できない指標の値は条件なしとして扱う
    （銘柄一覧の保有側フィルタと同じ流儀）。
    """
    # 選択肢に無い保存値は条件なしへ落とす（#760）。
    benefit_status = qp.get("benefit_status")
    if benefit_status not in _BENEFIT_STATUSES:
        # 旧「優待ありのみ」は「あり」として効かせる。
        benefit_status = (
            "あり" if qp.get("benefit") in ("1", "true") else None)
    filters = dict(
        reached=qp.get("reached") in ("1", "true"),
        benefit_status=benefit_status,
        # 旧表記の保存フィルタ・URL も新表記に正規化する（#1017）。
        policy=(normalize_policy(qp.get("policy"))
                if normalize_policy(qp.get("policy"))
                in _POLICY_VALUES else None),
        priority=(qp.get("priority")
                  if qp.get("priority") in _PRIORITY_VALUES else None),
    )
    for key in ("yield", "per", "pbr", "equity"):
        filters[f"{key}_min"] = _float_or_none(qp.get(f"{key}_min"))
        filters[f"{key}_max"] = _float_or_none(qp.get(f"{key}_max"))
    return filters


def _filtered_rows(qp):
    """フィルタ・ソート条件付きの行取得（行フラグメントと CSV で共用）。"""
    with db() as conn:
        return _load_rows(conn, qp.get("sort") or "", qp.get("dir") or "",
                          _filters_from_query(qp))


@router.get("/candidates")
def candidates_redirect(request: Request):
    """旧購入候補画面の入口は銘柄一覧の購入候補モードへ。"""
    query = request.url.query
    path = "/stocks/candidates"
    return RedirectResponse(
        f"{path}?{query}" if query else path, status_code=307)


@router.get("/stocks/candidates", response_class=HTMLResponse)
def candidates_page(request: Request):
    qp = initial_filter(request, "candidates", _FILTER_KEYS)
    filters = _filters_from_query(qp)
    active = any(v is not None and v is not False
                 for v in filters.values())
    with db() as conn:
        # 編集ダイアログの初期値は全候補分が要る（クリア後に
        # 現れる行も編集できるよう、editor は絞り込み前から作る）。
        all_rows = _load_rows(conn, *saved_sort(request, "candidates"))
        rows = (_load_rows(conn, *saved_sort(request, "candidates"),
                           filters) if active else all_rows)
        # 現在値の時点表示は他モードと同一の定義・文言で出す
        # （Issue #1023）。
        price_at = latest_holding_price_at(conn)
    editor = {
        r["code"]: dict(policy=r["policy"], memo=r["memo"],
                        target_price=r["target_price"],
                        priority=r["priority"])
        for r in all_rows
    }
    # 数値として解釈できない保存値は入力欄へも戻さず、条件なしの
    # 初期状態へ落とす（#788）。
    state = filter_state(qp, _FILTER_KEYS)
    # 方針フィルタは単一選択なので、復元値は文字列で渡す
    # （filter_state の複数値リストのままだと選択肢に一致しない）。
    state["policy"] = filters["policy"] or ""
    state["benefit_status"] = filters["benefit_status"] or ""
    for key in ("yield", "per", "pbr", "equity"):
        for bound in ("min", "max"):
            name = f"{key}_{bound}"
            if _float_or_none(state[name]) is None:
                state[name] = ""
    return templates.TemplateResponse(
        request, "candidates.html",
        dict(rows=rows, editor=editor, filter_state=state,
             price_at=price_at,
             nightly_batch_start_time=NIGHTLY_BATCH_START_TIME,
             filter_active=active,
             **list_view_context(request, "candidates")),
    )


@router.get("/stocks/candidates/rows", response_class=HTMLResponse)
def candidates_rows(request: Request):
    """フィルタ・ソート条件でサーバ側（DB）を絞り込んだ行フラグメント。

    条件をクエリで受け取り、表の行部分（<tr> 群）の HTML だけを
    返す。受け取る条件はソート（sort / dir）とフィルタ
    （reached / benefit / policy / priority と指標の上下限）。
    """
    rows = _filtered_rows(request.query_params)
    return templates.TemplateResponse(
        request, "candidates_rows.html", dict(rows=rows),
    )


@router.get("/stocks/candidates/export.csv")
def candidates_export(request: Request):
    """現在の絞り込み条件を適用した全件の CSV ダウンロード。

    絞り込み・並びは行フラグメントと同じ条件・同じ経路
    （_filtered_rows）を共用する。カラムは表示列の品ぞろえ
    （操作列除く）で、columns クエリで限定でき、未指定時は
    初期表示列。旧 CSV の表外列（1株配当・配当予想の開示日）
    は含めない。形式は UTF-8（BOM 付き）・CRLF、ファイル名は
    JST 当日の candidates-YYYYMMDD.csv とする。
    """
    qp = request.query_params
    rows = _filtered_rows(qp)
    text = csv_text(rows, CANDIDATE_COLUMNS, "normal",
                    qp.get("columns"), "candidate")
    filename = f"candidates-{datetime.now(JST):%Y%m%d}.csv"
    return Response(
        content=text.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )
