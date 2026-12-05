"""保有イベント参照画面（/holding-events）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import ACCOUNT_TYPES
from app.db import db
from app.core.derivation_trace import derive_trace
from app.formatting import fmt_price
from app.services import list_holding_events
from app.templating import templates

router = APIRouter()


# ------------------------------------------------------------ 保有イベント参照
# Issue #134: キー（銘柄×口座区分×証券会社）ごとのイベント列を導出の
# 処理順に表示する参照専用画面。種別・発生源の表示名は dashboard.html
# の KIND_LABEL／SOURCE_LABEL と同じ値を使う。
_KIND_LABEL = {
    "buy": "買い連動", "sell": "売り連動", "cancel": "取消",
    "delete": "削除", "add": "手動追加", "import": "インポート",
    "baseline": "保有状態", "correction": "訂正",
    "baseline_correction": "保有状態の訂正", "ratio": "分割・併合",
    "transfer": "移管・移動", "other_acquisition": "その他の取得",
}
_SOURCE_LABEL = {
    "buy_lot": "買い履歴", "sale": "売り履歴", "manual": "手動",
    "import": "インポート", "transfer": "株式イベント",
    "reprice": "株式イベント", "code_change": "株式イベント",
}


def _kind_label(event):
    if event.get("kind") == "transfer":
        if event.get("source_type") == "reprice":
            return "単価付け替え"
        if event.get("source_type") == "code_change":
            return "銘柄変更"
    return _KIND_LABEL.get(event.get("kind"), event.get("kind") or "")


def _event_content(event):
    kind = event.get("kind")
    if kind == "ratio":
        if event.get("ratio") is not None:
            return f"×{fmt_price(event['ratio'])}"
        if event.get("ratio_from") is not None and event.get("ratio_to") is not None:
            return f"{event['ratio_from']} → {event['ratio_to']}"
        return "―"
    parts = []
    if event.get("abs_shares") is not None:
        parts.append(f"{event['abs_shares']:,}株")
    if event.get("abs_avg_price") is not None:
        parts.append(f"平均取得単価 {fmt_price(event['abs_avg_price'])}円")
    if event.get("delta_shares") is not None:
        parts.append(f"{event['delta_shares']:+,}株")
    if event.get("price") is not None:
        parts.append(f"単価 {fmt_price(event['price'])}円")
    return "、".join(parts) if parts else "―"


def _matching_keys(conn, code, account_type, broker):
    """フィルタに合うキー（口座区分×証券会社）を返す（Issue #254）。

    証券会社・口座区分が空のときは条件に含めない（その銘柄の
    全キーが対象になる）。
    """
    sql = ("SELECT DISTINCT account_type, broker FROM holding_events"
           " WHERE code = %s")
    params = [code]
    if account_type:
        sql += " AND account_type = %s"
        params.append(account_type)
    if broker:
        sql += " AND broker = %s"
        params.append(broker)
    sql += " ORDER BY account_type, broker"
    return conn.execute(sql, params).fetchall()


def _rows_for_key(conn, code, key):
    """1キー分のイベント列を導出トレースの表示行にする。"""
    events = [
        dict(r)
        for r in list_holding_events(
            conn, code, key["account_type"], key["broker"])
    ]
    return [
        dict(
            trace_row,
            code=code,
            account_type=key["account_type"],
            broker=key["broker"],
            kind_label=_kind_label(trace_row["event"]),
            source_label=_SOURCE_LABEL.get(
                trace_row["event"].get("source_type"),
                trace_row["event"].get("source_type") or "",
            ),
            content=_event_content(trace_row["event"]),
        )
        for trace_row in derive_trace(events)
    ]


def _sorted_rows(conn, code, account_type, broker):
    """フィルタに合う行を発生日順（キー間は安定ソート）で返す。"""
    rows = []
    for key in _matching_keys(conn, code, account_type, broker):
        rows.extend(_rows_for_key(conn, code, key))
    # 表示はキー間でも発生日順にする（Issue #254 レビュー
    # 要対応-2）。導出（キーごとの derive_trace）は変えず、
    # ここで発生日だけをキーに安定ソートする: 同じ発生日の
    # 中ではキー内の導出順（trace の順序）がそのまま保たれる。
    # 記録日時（created_at）はキーに加えない。同日の導出順は
    # 記録順ではなく導出の処理順（基点→比率→差分など）で
    # 決まるため、記録日時で並べるとその順序が崩れる。
    # 発生日なし（旧モデル）の行は先頭に置く。
    rows.sort(key=lambda row: (
        row["event"].get("event_date") is not None,
        row["event"].get("event_date")))
    return rows


@router.get("/holding-events", response_class=HTMLResponse)
def holding_events_page(request: Request):
    # Issue #258（仕様変更）: ページ本体はイベントの行を描画しない。
    # フィルタ変更時に JS が /holding-events/rows からサーバ側で
    # 絞り込んだ行だけを取得し、表部分だけを差し替える。
    with db() as conn:
        key_rows = conn.execute(
            "SELECT DISTINCT e.code, e.account_type, e.broker, s.name"
            " FROM holding_events e"
            " LEFT JOIN stocks s ON s.code = e.code"
            " ORDER BY e.code, e.account_type, e.broker"
        ).fetchall()
    codes = []
    seen_codes = set()
    brokers = []
    seen_brokers = set()
    for r in key_rows:
        if r["code"] not in seen_codes:
            seen_codes.add(r["code"])
            codes.append(dict(code=r["code"], name=r["name"]))
        if r["broker"] and r["broker"] not in seen_brokers:
            seen_brokers.add(r["broker"])
            brokers.append(r["broker"])
    return templates.TemplateResponse(
        request, "holding_events.html",
        dict(rows=[], codes=codes, brokers=brokers,
             account_types=ACCOUNT_TYPES),
    )


@router.get("/holding-events/rows", response_class=HTMLResponse)
def holding_events_rows(request: Request):
    """フィルタ条件でサーバ側（DB）を絞り込んだ行フラグメント。

    条件（code／broker／account_type）をクエリで受け取り、表の行
    部分（<tr> 群）の HTML だけを返す。証券会社・口座区分が
    未指定（空・省略）なら条件に含めない（Issue #254）。
    銘柄が未指定のときは全件は返さず、0行を返す。
    """
    code = request.query_params.get("code") or ""
    account_type = request.query_params.get("account_type") or ""
    broker = request.query_params.get("broker") or ""
    rows = []
    if code:
        with db() as conn:
            rows = _sorted_rows(conn, code, account_type, broker)
    return templates.TemplateResponse(
        request, "holding_events_rows.html", dict(rows=rows),
    )
