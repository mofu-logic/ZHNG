"""AI相談の文脈の固定組み立て（Issue #75 第2段）。

銘柄の基本情報・現在値と前日比・保有状況・配当優待の事実・
既存の判断・直近の売買履歴を、相談レコードの控えとして保存する
文に組み立てる。過去の相談は含めない。
"""
from app.formatting import fnum, fmt_price


# ---------------------------------------------------------------- 文脈

def _price_lines(conn, code):
    row = conn.execute(
        "SELECT price FROM price_points WHERE code = %s"
        " ORDER BY captured_at DESC LIMIT 1", (code,),
    ).fetchone()
    snap = conn.execute(
        "SELECT close_price, prev_close FROM daily_snapshots"
        " WHERE code = %s ORDER BY snap_date DESC LIMIT 1", (code,),
    ).fetchone()
    price = fnum(row["price"]) if row else None
    if price is None and snap is not None:
        price = fnum(snap["close_price"])
    prev = fnum(snap["prev_close"]) if snap is not None else None
    lines = []
    if price is not None:
        lines.append(f"現在値: {fmt_price(price)}円")
    if prev is not None:
        lines.append(f"前日終値: {fmt_price(prev)}円")
        if price is not None:
            lines.append(
                f"前日比: {fmt_price(price - prev)}円"
                f"（{((price - prev) / prev * 100) if prev else 0:.2f}%）")
    return lines, price


def _holding_lines(conn, code, price):
    rows = conn.execute(
        "SELECT * FROM holdings WHERE code = %s"
        " ORDER BY account_type, broker", (code,),
    ).fetchall()
    if not rows:
        return ["保有なし（この銘柄は保有していません）"]
    lines = []
    for r in rows:
        avg = fnum(r["avg_price"]) or 0.0
        shares = r["shares"]
        parts = [
            f"口座区分: {r['account_type']}",
            f"証券会社: {r['broker'] or '―'}",
            f"株数: {shares:,}株",
            f"平均取得単価: {fmt_price(avg)}円",
        ]
        if price is not None:
            parts.append(f"評価額: {fmt_price(price * shares)}円")
            parts.append(f"損益: {fmt_price((price - avg) * shares)}円")
        lines.append("- " + "、".join(parts))
    total_shares = sum(r["shares"] for r in rows)
    total = [f"合計: 株数: {total_shares:,}株"]
    if price is not None:
        total.append(f"評価額: {fmt_price(price * total_shares)}円")
        total.append(
            "損益: " + fmt_price(sum(
                (price - (fnum(r["avg_price"]) or 0.0)) * r["shares"]
                for r in rows)) + "円")
    lines.append("- " + "、".join(total))
    return lines


def _benefit_lines(conn, code, price=None):
    row = conn.execute(
        "SELECT d.dividend_forecast, d.dividend_auto,"
        " b.benefit_value, b.benefit_desc, b.benefit_status"
        " FROM dividend_benefits d"
        " LEFT JOIN benefits b ON b.code = d.code WHERE d.code = %s",
        (code,),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT NULL AS dividend_forecast, NULL AS dividend_auto,"
            " benefit_value, benefit_desc, benefit_status"
            " FROM benefits WHERE code = %s", (code,),
        ).fetchone()
    if row is None:
        return ["配当・優待の情報は未登録"]
    dividend = row["dividend_auto"]
    if dividend is None:
        dividend = row["dividend_forecast"]
    dividend = fnum(dividend)
    benefit_value = fnum(row["benefit_value"])
    lines = []
    if dividend is not None:
        lines.append(f"1株配当: {fmt_price(dividend)}円")
        if price:
            lines.append(f"配当利回り: {dividend / price * 100:.2f}%")
    # 優待込み利回りは詳細画面（Issue #327 の統一式）に合わせ、配当が
    # 無い優待のみの銘柄でも配当0として現在値があれば出す。
    if price and (dividend is not None or benefit_value is not None):
        total_shares = conn.execute(
            "SELECT COALESCE(SUM(shares), 0) AS n FROM holdings"
            " WHERE code = %s", (code,),
        ).fetchone()["n"] or 100
        yb = ((dividend or 0.0) * total_shares
              + (benefit_value or 0.0)) / (price * total_shares)
        lines.append(f"優待込み利回り: {yb * 100:.2f}%")
    if row["benefit_value"] is not None:
        lines.append(f"優待体感額: {fmt_price(row['benefit_value'])}円")
    if row["benefit_status"]:
        lines.append(f"優待の状態: {row['benefit_status']}")
    if row["benefit_desc"]:
        lines.append(f"優待の内容: {row['benefit_desc']}")
    return lines or ["配当・優待の情報は未登録"]


def _judgment_lines(conn, code):
    lines = []
    j = conn.execute(
        "SELECT * FROM stock_judgments WHERE code = %s", (code,),
    ).fetchone()
    if j is not None:
        lines.append(
            f"保有の判断: 方針={j['policy'] or '―'}、"
            f"判断メモ={j['judgment_note'] or '―'}、"
            f"売却候補={'はい' if j['funding_target'] else 'いいえ'}")
    c = conn.execute(
        "SELECT * FROM candidates WHERE code = %s", (code,),
    ).fetchone()
    if c is not None:
        lines.append(
            f"購入候補の判断: 方針={c['policy'] or '―'}、"
            f"メモ={c['memo'] or '―'}、"
            f"希望購入価格={fmt_price(c['target_price'])}円、"
            f"優先度={c['priority'] or '―'}")
    return lines or ["既存の判断は未登録"]


def _trade_lines(conn, code):
    lines = []
    buys = conn.execute(
        "SELECT * FROM buy_lots WHERE code = %s"
        " ORDER BY COALESCE(executed_date, order_start_date) DESC NULLS LAST,"
        " id DESC LIMIT 5", (code,),
    ).fetchall()
    for r in buys:
        day = r["executed_date"] or r["order_start_date"]
        lines.append(
            f"買い: {day}、状態={r['status']}、"
            f"口座={r['account_type'] or '―'}、"
            f"株数={r['executed_shares'] if r['executed_shares'] is not None else r['shares']}株、"
            f"単価={fmt_price(r['avg_price'])}円")
    sales = conn.execute(
        "SELECT * FROM sales WHERE code = %s"
        " ORDER BY COALESCE(executed_date, order_start_date) DESC NULLS LAST,"
        " id DESC LIMIT 5", (code,),
    ).fetchall()
    for r in sales:
        day = r["executed_date"] or r["order_start_date"]
        lines.append(
            f"売り: {day}、状態={r['status']}、"
            f"口座={r['account_type'] or '―'}、"
            f"株数={r['executed_shares'] if r['executed_shares'] is not None else r['sell_shares']}株、"
            f"売り単価={fmt_price(r['sell_price'])}円、"
            f"損益={fmt_price(r['profit'])}円")
    return lines or ["直近の売買履歴はありません"]


def build_context(conn, code):
    """文脈を固定組み立てで作る。過去の相談は含めない。"""
    stock = conn.execute(
        "SELECT * FROM stocks WHERE code = %s", (code,),
    ).fetchone()
    name = stock["name"] if stock else code
    market = stock["market"] if stock else "―"
    price_lines, price = _price_lines(conn, code)
    sections = [
        "## 基本情報\n"
        f"銘柄名: {name}\n銘柄コード: {code}\n市場: {market}",
        "## 現在値と前日比\n" + "\n".join(price_lines or ["現在値は未取得"]),
        "## 保有状況\n" + "\n".join(_holding_lines(conn, code, price)),
        "## 配当・優待の事実\n" + "\n".join(
            _benefit_lines(conn, code, price)),
        "## 既存の判断\n" + "\n".join(_judgment_lines(conn, code)),
        "## 直近の売買履歴\n" + "\n".join(_trade_lines(conn, code)),
    ]
    return "\n\n".join(sections)


def stock_exists(conn, code):
    return conn.execute(
        "SELECT 1 FROM stocks WHERE code = %s"
        " UNION ALL SELECT 1 FROM holdings WHERE code = %s"
        " UNION ALL SELECT 1 FROM candidates WHERE code = %s"
        " UNION ALL SELECT 1 FROM dividend_benefits WHERE code = %s"
        " LIMIT 1", (code, code, code, code),
    ).fetchone() is not None


