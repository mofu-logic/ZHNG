"""購入候補画面（/candidates）と行フラグメント（/candidates/rows）。"""
import csv
import io
import math
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from app.config import JST
from app.core.judgments import normalize_policy
from app.core.list_columns import (
    CANDIDATE_COLUMNS,
    display_mode,
    list_view_context,
)
from app.db import db
from app.formatting import (
    fmt_pct_signed,
    fmt_pct_value,
    fmt_price,
    fmt_signed,
)
from app.routes.pages.common import filter_state, initial_filter, saved_sort
from app.routes.serializers import _candidate_out
from app.services import list_candidate_rows
from app.templating import templates

router = APIRouter()

# CSV の列は画面の表の表示項目と揃える（操作列は除く）。
# 1株配当・配当予想の開示日は表から外したが CSV には残す
# （Issue #956。銘柄詳細でも確認できる）。
_CSV_HEADERS = [
    "銘柄コード", "銘柄名", "優待", "現在値", "前日比",
    "1株配当（会社予想）", "配当予想の開示日",
    "配当利回り", "PER（会社予想）", "PBR",
    "自己資本比率", "ROE", "方針", "優先度",
    "メモ", "希望購入価格", "判断更新日",
]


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
    （保有銘柄一覧の _float_or_none と同じ流儀）。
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
    """フィルタ・ソート条件付きの行取得（/candidates/rows と CSV で共用）。"""
    with db() as conn:
        return _load_rows(conn, qp.get("sort") or "", qp.get("dir") or "",
                          _filters_from_query(qp))


@router.get("/candidates", response_class=HTMLResponse)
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
             benefit_editor={
                 r["code"]: dict(
                     benefit_value=r["benefit_value"],
                     benefit_desc=r["benefit_desc"],
                     benefit_status=r["benefit_status"] or "未設定",
                     benefit_record_months=list(
                         r["benefit_record_months"] or []),
                     benefit_official_url=r["benefit_official_url"],
                 ) for r in all_rows
             },
             **list_view_context(
                 request, "candidates", CANDIDATE_COLUMNS)),
    )


@router.get("/candidates/rows", response_class=HTMLResponse)
def candidates_rows(request: Request):
    """フィルタ・ソート条件でサーバ側（DB）を絞り込んだ行フラグメント。

    Issue #262 単位F: 条件をクエリで受け取り、表の行部分（<tr> 群）の
    HTML だけを返す。受け取る条件はソート（sort / dir）とフィルタ
    （reached / benefit / policy / priority と指標の上下限）。
    """
    rows = _filtered_rows(request.query_params)
    return templates.TemplateResponse(
        request, "candidates_rows.html",
        dict(rows=rows,
             display_mode=display_mode(request, "candidates")),
    )


def _csv_row(r):
    """画面の表の1行を CSV の1行にする（整形は画面表示と同じ関数を使う）。"""
    if r["change"] is None:
        change = "―"
    else:
        change = f"{fmt_signed(r['change'])}（{fmt_pct_signed(r['change_pct'])}）"
    return [
        r["code"],
        r["name"] or "",
        r["benefit_status"],
        fmt_price(r["close_price"]),
        change,
        fmt_price(r["dividend_forecast"]),
        r["dividend_disc_date"] or "―",
        fmt_pct_value(r["dividend_yield"]),
        fmt_price(r["per"]),
        fmt_price(r["pbr"]),
        fmt_pct_value(r["equity_ratio"]),
        fmt_pct_value(r["roe"]),
        r["policy"] or "",
        r["priority"] or "",
        r["memo"] or "",
        fmt_price(r["target_price"]),
        r["judgment_updated_on"] or "―",
    ]


def _csv_text(rows):
    """行の一覧を CSV 文字列にする（ヘッダー付き、CRLF）。"""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(_CSV_HEADERS)
    for r in rows:
        writer.writerow(_csv_row(r))
    return buf.getvalue()


@router.get("/candidates/export.csv")
def candidates_export(request: Request):
    """現在の絞り込み条件を適用した全件の CSV ダウンロード。

    絞り込み・並びは /candidates/rows と同じ条件・同じ経路
    （_filtered_rows）を共用する。
    形式は UTF-8（BOM 付き）・CRLF、ファイル名は JST 当日の
    candidates-YYYYMMDD.csv とする。
    """
    rows = _filtered_rows(request.query_params)
    filename = f"candidates-{datetime.now(JST):%Y%m%d}.csv"
    return Response(
        content=_csv_text(rows).encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )
