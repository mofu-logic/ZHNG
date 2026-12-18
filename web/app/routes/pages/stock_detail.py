"""銘柄詳細画面（/stocks/{銘柄コード}）。

仕様の正は docs/screens/stock-detail.md。1銘柄について保有の状態・
判断・配当・優待の事実・履歴・操作を節立てで出す。判断の保存は
既存 API（stock-judgments／candidates の PUT）へ画面側 JS から
即時保存する（設定画面と同じパターン）。操作節の訂正はキーごとの
実効基点イベントを特定して既存の基点訂正 API へ、実績合わせは
既存の holdings/{id}/align へ、それぞれ画面側 JS から接続する。
"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.ai_consultation import load_ai_section
from app.core.derivation_trace import derive_trace
from app.db import db
from app.formatting import fmt_price, fnum
from app.routes.pages.common import _dividend_value
from app.routes.serializers import _buy_out, _sale_out
from app.services import list_holding_events
from app.templating import templates

router = APIRouter()

# ------------------------------------------------------------ イベント列の表示行
# 種別・発生源の表示名はここで定義する（旧保有イベント画面から移設）。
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
    return _KIND_LABEL.get(event.get("kind"), "不明")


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
            kind_label=_kind_label(trace_row["event"]),
            source_label=_SOURCE_LABEL.get(
                trace_row["event"].get("source_type"), "不明",
            ),
            content=_event_content(trace_row["event"]),
        )
        for trace_row in derive_trace(events)
    ]


def _event_rows(conn, code):
    """その銘柄の全キーの行を発生日順に返す。

    旧保有イベント画面のフィルタ（口座区分・証券会社による
    絞り込み）は、唯一の利用者である本画面が常に全キーを対象に
    していたため移設時に落とした。
    """
    keys = conn.execute(
        "SELECT DISTINCT account_type, broker FROM holding_events"
        " WHERE code = %s ORDER BY account_type, broker",
        (code,),
    ).fetchall()
    rows = []
    for key in keys:
        rows.extend(_rows_for_key(conn, code, key))
    # 表示はキー間でも発生日順にする。導出（キーごとの
    # derive_trace）は変えず、ここで発生日だけをキーに安定
    # ソートする: 同じ発生日の中ではキー内の導出順が保たれる。
    # 発生日なし（旧モデル）の行は先頭に置く。
    rows.sort(key=lambda row: (
        row["event"].get("event_date") is not None,
        row["event"].get("event_date")))
    return rows


POLICY_PARTS = ["値上がり", "配当", "優待"]


def _price_info(conn, code):
    """現在値（price_points の直近）と前日比。

    前日終値の正は daily_snapshots.prev_close（直近行）。
    price_points が無い場合はスナップショットの終値で補う。
    """
    row = conn.execute(
        "SELECT price FROM price_points WHERE code = %s"
        " ORDER BY captured_at DESC LIMIT 1",
        (code,),
    ).fetchone()
    snap = conn.execute(
        "SELECT close_price, prev_close FROM daily_snapshots"
        " WHERE code = %s ORDER BY snap_date DESC LIMIT 1",
        (code,),
    ).fetchone()
    price = fnum(row["price"]) if row else None
    if price is None and snap is not None:
        price = fnum(snap["close_price"])
    prev = fnum(snap["prev_close"]) if snap is not None else None
    change = price - prev if price is not None and prev else None
    return dict(
        price=price, prev_close=prev, change=change,
        change_pct=(change / prev * 100) if change is not None else None,
    )


def _effective_baseline(conn, code, account_type, broker):
    """キー（口座区分×証券会社）の実効基点イベント。

    導出は発生日の昇順に基点を適用するため、実効基点は発生日が
    最も新しい基点とする。発生日は、その基点への最新の
    baseline_correction で置き換わった後の値を返す（保有銘柄
    一覧側の訂正フローの初期値と同じ）。基点が無いキーは None。
    """
    return conn.execute(
        "SELECT b.id, COALESCE(c.event_date, b.event_date) AS event_date"
        " FROM holding_events b"
        " LEFT JOIN LATERAL ("
        "   SELECT event_date FROM holding_events"
        "   WHERE corrects_event_id = b.id"
        "     AND kind = 'baseline_correction' AND voided_at IS NULL"
        "   ORDER BY id DESC LIMIT 1) c ON TRUE"
        " WHERE b.code = %s AND b.account_type = %s"
        "   AND b.broker IS NOT DISTINCT FROM %s"
        "   AND b.kind = 'baseline' AND b.voided_at IS NULL"
        "   AND b.event_date IS NOT NULL"
        " ORDER BY COALESCE(c.event_date, b.event_date) DESC, b.id DESC"
        " LIMIT 1",
        (code, account_type, broker),
    ).fetchone()


def _holding_items(conn, code, price):
    items = []
    for r in conn.execute(
        "SELECT * FROM holdings WHERE code = %s"
        " ORDER BY account_type, broker",
        (code,),
    ).fetchall():
        avg = fnum(r["avg_price"]) or 0.0
        shares = r["shares"]
        baseline = _effective_baseline(
            conn, code, r["account_type"], r["broker"])
        item = dict(r)
        item.update(
            avg_price_num=avg,
            value=price * shares if price is not None else None,
            pnl=(price - avg) * shares if price is not None else None,
            pnl_ratio=(price - avg) / avg if price is not None and avg else None,
            baseline_event_id=baseline["id"] if baseline else None,
            baseline_date=baseline["event_date"] if baseline else None,
        )
        items.append(item)
    return items


def _holdings_total(items, price):
    if len(items) < 2:
        return None
    shares = sum(h["shares"] for h in items)
    cost = sum(h["avg_price_num"] * h["shares"] for h in items)
    value = price * shares if price is not None else None
    pnl = value - cost if value is not None else None
    return dict(
        shares=shares,
        avg_price=cost / shares if shares else None,
        value=value, pnl=pnl,
        pnl_ratio=pnl / cost if pnl is not None and cost else None,
    )


def _benefit_facts(conn, code, holdings, price):
    row = conn.execute(
        "SELECT d.dividend_forecast, d.dividend_auto,"
        " d.dividend_disc_date,"
        " b.benefit_value, b.benefit_desc, b.benefit_status"
        " FROM dividend_benefits d"
        " LEFT JOIN benefits b ON b.code = d.code WHERE d.code = %s",
        (code,),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT NULL AS dividend_forecast, NULL AS dividend_auto,"
            " NULL AS dividend_disc_date,"
            " benefit_value, benefit_desc, benefit_status"
            " FROM benefits WHERE code = %s",
            (code,),
        ).fetchone()
    if row is None:
        return dict(dividend=None, dividend_disc_date=None,
                    dividend_yield=None, yb_yield=None,
                    benefit_value=None, benefit_desc=None,
                    benefit_status=None)
    dividend = None
    if row["dividend_auto"] is not None or row["dividend_forecast"] is not None:
        dividend = _dividend_value(row)
    benefit_value = fnum(row["benefit_value"])
    total_shares = sum(h["shares"] for h in holdings) or 100
    div_yield = dividend / price if dividend is not None and price else None
    yb_yield = None
    if dividend is not None and price:
        yb_yield = (dividend * total_shares + (benefit_value or 0.0)) / (
            price * total_shares)
    return dict(
        dividend=dividend,
        dividend_disc_date=row.get("dividend_disc_date"),
        dividend_yield=div_yield, yb_yield=yb_yield,
        benefit_value=benefit_value, benefit_desc=row["benefit_desc"],
        benefit_status=row["benefit_status"],
    )


def _indicator_facts(conn, code):
    """最新スナップショットの指標（PBR・自己資本比率・時価総額・ROE）。

    値はJ-Quants財務サマリーから反映されたもので（ROEは通期ROE項目そのもの）、
    項目ごとの根拠開示日を併せて返す。行が無ければ全てNone。
    """
    row = conn.execute(
        "SELECT pbr, pbr_disc_date, equity_ratio,"
        " equity_ratio_disc_date, market_cap_m, market_cap_disc_date,"
        " roe, roe_disc_date"
        " FROM daily_snapshots WHERE code = %s"
        " ORDER BY snap_date DESC LIMIT 1", (code,)).fetchone()
    if row is None:
        return dict(pbr=None, pbr_disc_date=None, equity_ratio=None,
                    equity_ratio_disc_date=None, market_cap_m=None,
                    market_cap_disc_date=None, roe=None,
                    roe_disc_date=None)
    return dict(
        pbr=fnum(row["pbr"]), pbr_disc_date=row["pbr_disc_date"],
        equity_ratio=fnum(row["equity_ratio"]),
        equity_ratio_disc_date=row["equity_ratio_disc_date"],
        market_cap_m=fnum(row["market_cap_m"]),
        market_cap_disc_date=row["market_cap_disc_date"],
        roe=fnum(row["roe"]), roe_disc_date=row["roe_disc_date"])


def _load_detail(conn, code):
    stock = conn.execute(
        "SELECT * FROM stocks WHERE code = %s", (code,)).fetchone()
    price = _price_info(conn, code)
    holdings = _holding_items(conn, code, price["price"])
    judgment = conn.execute(
        "SELECT * FROM stock_judgments WHERE code = %s", (code,)).fetchone()
    candidate = conn.execute(
        "SELECT * FROM candidates WHERE code = %s", (code,)).fetchone()
    facts = _benefit_facts(conn, code, holdings, price["price"])
    indicators = _indicator_facts(conn, code)
    has_master = conn.execute(
        "SELECT 1 FROM dividend_benefits WHERE code = %s"
        " UNION ALL SELECT 1 FROM benefits WHERE code = %s LIMIT 1",
        (code, code)).fetchone()
    buys = [_buy_out(r) for r in conn.execute(
        "SELECT * FROM buy_lots WHERE code = %s"
        " ORDER BY order_start_date, id", (code,)).fetchall()]
    sales = [_sale_out(r) for r in conn.execute(
        "SELECT * FROM sales WHERE code = %s"
        " ORDER BY order_start_date, id", (code,)).fetchall()]
    events = _event_rows(conn, code)
    return dict(
        stock=dict(stock) if stock else None, price=price,
        holdings=holdings,
        holdings_total=_holdings_total(holdings, price["price"]),
        judgment=dict(judgment) if judgment else None,
        candidate=dict(candidate) if candidate else None,
        facts=facts, indicators=indicators,
        buys=buys, sales=sales, events=events,
        exists=bool(stock or candidate or holdings or has_master),
    )


@router.get("/stocks/{code}", response_class=HTMLResponse)
def stock_detail(request: Request, code: str):
    code = code.strip().upper()
    with db() as conn:
        detail = _load_detail(conn, code)
        ai_section = load_ai_section(conn, code) if detail["exists"] else {}
    context = dict(code=code, policy_parts=POLICY_PARTS, **detail, **ai_section)
    if not detail["exists"]:
        return templates.TemplateResponse(
            request, "stock_detail.html", context, status_code=404)
    return templates.TemplateResponse(
        request, "stock_detail.html", context)
