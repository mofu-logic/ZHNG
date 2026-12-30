"""部品見本画面（/component-catalog）と行フラグメント。

Issue #271: DESIGN.md 第6節「部品目録」の部品を、実際のマクロ・
CSS・base.html の共通スクリプトで描画して確認する画面。実データは
扱わず、この画面専用の固定の見本データだけを使う。
"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.routes.pages.common import initial_filter, saved_sort
from app.templating import templates

router = APIRouter()

# 見本データ（実データではない、この画面専用の固定データ）。
# コード・現在値は並べ替えの確認ができるよう重複させない。
SAMPLE_ROWS = [
    dict(code="7203.T", name="トヨタ自動車", price=2850,
         policy="配当",
         memo="配当の安定感を確認しながら長期で保有する想定の見本メモです"),
    dict(code="6758.T", name="ソニーグループ", price=13450,
         policy="値上がり・配当",
         memo="業績の変化を四半期ごとに確認する"),
    dict(code="8306.T", name="三菱UFJフィナンシャル・グループ",
         price=1520, policy="配当・優待", memo="金利動向を注視する"),
    dict(code="9984.T", name="ソフトバンクグループ", price=9120,
         policy="値上がり", memo="成長期待"),
]

_SORTABLE_KEYS = {"code", "name", "price", "policy", "memo"}


def _sample_rows(q="", sort_key="", sort_dir=""):
    """見本データを絞り込み・並べ替える（サーバ側処理、#262 の方式）。"""
    rows = list(SAMPLE_ROWS)
    if q:
        # 検索欄の表示（銘柄名・コード）どおり、一致対象は
        # 銘柄名とコードだけとする。
        needle = q.lower()
        rows = [r for r in rows
                if needle in r["name"].lower()
                or needle in r["code"].lower()]
    if sort_key in _SORTABLE_KEYS:
        rows.sort(key=lambda r: r[sort_key],
                  reverse=(sort_dir == "desc"))
    return rows


@router.get("/component-catalog", response_class=HTMLResponse)
def component_catalog_page(request: Request):
    # 保存済みフィルタ（検索文字列、#910）。URL明示指定が
    # 保存値より優先する。数値チップは見本表示のみで
    # 絞り込みに未配線のため保存対象外。
    qp = initial_filter(request, "catalog-table", ("q",))
    q = qp.get("q") or ""
    sort_key, sort_dir = saved_sort(request, "catalog-table")
    rows = _sample_rows(q, sort_key or "", sort_dir or "")
    return templates.TemplateResponse(
        request, "component_catalog.html",
        dict(rows=rows, filter_q=q),
    )


@router.get("/component-catalog/rows", response_class=HTMLResponse)
def component_catalog_rows(request: Request):
    qp = request.query_params
    rows = _sample_rows(qp.get("q") or "", qp.get("sort") or "",
                        qp.get("dir") or "")
    return templates.TemplateResponse(
        request, "component_catalog_rows.html", dict(rows=rows),
    )
