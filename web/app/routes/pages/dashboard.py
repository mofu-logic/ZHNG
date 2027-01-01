"""銘柄一覧画面の保有／優待／すべてモードと行フラグメント。

購入候補モードは candidates.py が持ち、4モードで1つの画面
（メニュー「銘柄一覧」・タブ切り替え）として見せる
（Issue #1015）。行の取り出し・フィルタ・並べ替えは
core.stock_list、列定義は core.list_columns、CSV の整形は
core.stock_list_csv が正。
"""
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.config import ACCOUNT_TYPES, DISTRIBUTION_COURSES, JST
from app.core.investment_trusts import list_investment_trusts
from app.core.kpi_cards import build_cards, load_config
from app.core.list_columns import MODE_COLUMNS, list_view_context
from app.core.stock_list import (
    FILTER_KEYS,
    INPUT_KEYS,
    filter_active,
    filters_from_query,
    load_holding_items,
    load_stock_list_items,
    yield_values,
)
from app.core.stock_list_csv import csv_text
from app.db import db
from app.fetch_scheduler import NIGHTLY_BATCH_START_TIME
from app.formatting import fnum
from app.routes.pages.common import filter_state, initial_filter, saved_sort
from app.settings import get_settings
from app.templating import templates

router = APIRouter()

# KPI・投資信託・保有の主アクションを出すモード。優待は表だけ。
_WITH_KPI_MODES = ("holdings", "all")


def _filter_state(qp):
    """テンプレート復元用の状態。利回りは読み替え後の値を持つ。"""
    state = filter_state(qp, FILTER_KEYS)
    state.update(yield_values(qp))
    return state


def _redirect_with_query(request, path):
    query = request.url.query
    return RedirectResponse(
        f"{path}?{query}" if query else path, status_code=307)


@router.get("/")
def root_redirect(request: Request):
    """トップは銘柄一覧の保有モードへ（旧保有銘柄一覧の入口）。"""
    return _redirect_with_query(request, "/stocks/holdings")


def _stock_list_page(request, mode):
    meta_table = {"holdings": "holdings", "benefits": "stock-benefits",
                  "all": "stock-all"}[mode]
    qp = initial_filter(request, meta_table, INPUT_KEYS)
    with db() as conn:
        st = get_settings(conn)
        brokers = conn.execute(
            "SELECT name FROM brokers ORDER BY sort_order, name"
        ).fetchall()
        filters = filters_from_query(
            qp, broker_names={b["name"] for b in brokers})
        sort = saved_sort(request, meta_table)
        # KPI は全保有が対象で、保存フィルタの影響を受けない。
        all_items, price_at = load_holding_items(
            conn, {}, *saved_sort(request, "holdings"))
        if mode == "holdings" and not filter_active(filters):
            items = all_items
        else:
            items, _ = load_stock_list_items(
                conn, mode, filters, *sort)
        trust_view = list_investment_trusts(
            conn, *saved_sort(request, "investment-trusts"))
        kpi_config = load_config(conn)

    # KPIカードは設定の並び順で、表示ONのものだけを出す。
    # 値と補足の組み立ては core.kpi_cards が正（設定画面と共通）。
    kpi_cards, kpi_notes = build_cards(
        all_items, trust_view, st, kpi_config)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        dict(items=items, total_holdings=len(all_items),
             filter_active=filter_active(filters),
             filter_state=_filter_state(qp),
             show_kpi=mode in _WITH_KPI_MODES,
             kpi_cards=[c for c in kpi_cards if c["visible"]],
             kpi_columns=kpi_config["columns"],
             kpi_notes=kpi_notes,
             price_at=price_at, accounts=list(ACCOUNT_TYPES),
             brokers=brokers, trust_rows=trust_view["items"],
             editor=[{**item,
                      "base_date": item["base_date"].isoformat()}
                     for item in trust_view["items"]],
             nightly_batch_start_time=NIGHTLY_BATCH_START_TIME,
             account_types=ACCOUNT_TYPES,
             distribution_courses=DISTRIBUTION_COURSES,
             benefit_editor={
                 item["code"]: dict(
                     benefit_value=fnum(item["benefit_value"]),
                     benefit_desc=item["benefit_desc"],
                     benefit_status=item["benefit_status"] or "未設定",
                     benefit_record_months=list(
                         item["benefit_record_months"] or []),
                     benefit_official_url=item["benefit_official_url"],
                 ) for item in all_items
             },
             **list_view_context(request, mode),
             ),
    )


@router.get("/stocks/holdings", response_class=HTMLResponse)
def holdings_page(request: Request):
    return _stock_list_page(request, "holdings")


@router.get("/stocks/benefits", response_class=HTMLResponse)
def benefits_page(request: Request):
    return _stock_list_page(request, "benefits")


@router.get("/stocks/all", response_class=HTMLResponse)
def all_page(request: Request):
    return _stock_list_page(request, "all")


def _rows_response(request, mode):
    """フィルタ・ソート条件でサーバ側（DB）を絞り込んだ行フラグメント。

    条件をクエリで受け取り、表の行部分（<tr> 群）の HTML だけを
    返す。条件の意味は画面のフィルタと同じ。
    """
    qp = request.query_params
    filters = filters_from_query(qp)
    with db() as conn:
        items, _price_at = load_stock_list_items(
            conn, mode, filters, qp.get("sort") or "",
            qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "dashboard_rows.html",
        dict(items=items, stock_mode=mode),
    )


@router.get("/stocks/holdings/rows", response_class=HTMLResponse)
def holdings_rows(request: Request):
    return _rows_response(request, "holdings")


@router.get("/stocks/benefits/rows", response_class=HTMLResponse)
def benefits_rows(request: Request):
    return _rows_response(request, "benefits")


@router.get("/stocks/all/rows", response_class=HTMLResponse)
def all_rows(request: Request):
    return _rows_response(request, "all")


def _export_response(request, mode):
    """現在の絞り込み条件を適用した全件の CSV ダウンロード。

    絞り込み・並びは行フラグメントと同じ条件・同じ経路を共用
    する。カラムは表示列の品ぞろえ（操作列除く）で、columns
    クエリで限定でき、未指定時は初期表示列。形式は UTF-8
    （BOM 付き）・CRLF、ファイル名は JST 当日の
    <モード>-YYYYMMDD.csv とする。
    """
    qp = request.query_params
    filters = filters_from_query(qp)
    with db() as conn:
        items, _price_at = load_stock_list_items(
            conn, mode, filters, qp.get("sort") or "",
            qp.get("dir") or "")
    column_mode = "benefit" if mode == "benefits" else "normal"
    text = csv_text(items, MODE_COLUMNS[mode], column_mode,
                    qp.get("columns"), "holding")
    filename = f"{mode}-{datetime.now(JST):%Y%m%d}.csv"
    return Response(
        content=text.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.get("/stocks/holdings/export.csv")
def holdings_export(request: Request):
    return _export_response(request, "holdings")


@router.get("/stocks/benefits/export.csv")
def benefits_export(request: Request):
    return _export_response(request, "benefits")


@router.get("/stocks/all/export.csv")
def all_export(request: Request):
    return _export_response(request, "all")


@router.get("/investment-trusts/rows", response_class=HTMLResponse)
def investment_trusts_rows(request: Request):
    """投資信託の表の行フラグメント（サーバ側ソート、ADR-008）。

    銘柄一覧の投資信託の表だけを並べ替えて差し替える。
    条件はソート（sort / dir）だけを受け取る。
    """
    qp = request.query_params
    with db() as conn:
        view = list_investment_trusts(
            conn, qp.get("sort") or "", qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "investment_trusts_rows.html",
        dict(trust_rows=view["items"]),
    )
