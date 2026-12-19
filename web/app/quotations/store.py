"""株式相場表の保存と取り込み記録（Issue #502）。

見出し由来の市場区分・カテゴリ・業種・銘柄名略称は、相場表由来
マスタ（quotation_master）に市場ごとに保持する。市場ごとの最新
取り込み分だけが有効で、同日再取り込みはその市場分を置き換え、
古い日付の取り込みでは巻き戻さない。

保存は部分更新: daily_snapshots の相場表で取れる列（終値・前日終値・
始値・高値・安値・出来高）だけを更新し、配当予想・PER・PBR・時価総額・
自己資本比率は既存値を残す（従来の _store_snapshot は行全体を
上書きするため、相場表経路では使わない）。

売買なし行は前日終値を引き継ぐ。引き継ぎ元は取り込み日より前の
直近スナップショットの終値で、無ければ同日既存行の終値、それも
無ければ終値なし（NULL）のままにする。

現在値履歴（price_points）は登録銘柄だけに入れる。全銘柄分は
daily_snapshots が正であり、履歴を全件分持つ意味は無いためである。
captured_at は相場表の日の15:30 JSTに固定し、同じ日時の既存行を
置き換えることで再取り込みを冪等にする。

重複上場銘柄は複数市場の相場表に現れる。日次スナップショットは
銘柄×日で1行のため、東証を優先し、他市場は同日の行が既にある
銘柄を上書きしない（登録銘柄の市場が取り込み市場と一致する場合
だけ上書きする）。東証分がまだ無い日は他市場が補完し、後から
東証分が来ればそちらで上書きされる。
"""
from datetime import datetime, time

from app.config import JST
from app.quotations.parse import MARKETS

_UPSERT_SQL = (
    "INSERT INTO daily_snapshots(code, snap_date, close_price,"
    " prev_close, open_price, day_high, day_low, volume)"
    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
    " ON CONFLICT (code, snap_date) DO UPDATE SET"
    " close_price=EXCLUDED.close_price,"
    " prev_close=COALESCE(EXCLUDED.prev_close,"
    "   daily_snapshots.prev_close),"
    " open_price=EXCLUDED.open_price,"
    " day_high=EXCLUDED.day_high,"
    " day_low=EXCLUDED.day_low,"
    " volume=EXCLUDED.volume"
)


def _prev_closes(conn, snap_date):
    """取り込み日より前の直近終値をコードごとに返す（引き継ぎ用）。"""
    rows = conn.execute(
        "SELECT DISTINCT ON (code) code, close_price"
        " FROM daily_snapshots"
        " WHERE snap_date < %s AND close_price IS NOT NULL"
        " ORDER BY code, snap_date DESC",
        (snap_date,),
    ).fetchall()
    return {r["code"]: float(r["close_price"]) for r in rows}


def _same_day_closes(conn, snap_date):
    rows = conn.execute(
        "SELECT code, close_price FROM daily_snapshots"
        " WHERE snap_date = %s AND close_price IS NOT NULL",
        (snap_date,),
    ).fetchall()
    return {r["code"]: float(r["close_price"]) for r in rows}


def store_rows(conn, market, snap_date, rows):
    """相場表の全行を部分更新で保存する。呼び出し側がコミットする。

    戻り値は {"row_count", "no_trade_count"}。
    """
    prev_closes = _prev_closes(conn, snap_date)
    same_day = _same_day_closes(conn, snap_date)
    registered = {
        r["code"]: r["market"]
        for r in conn.execute(
            "SELECT code, market FROM stocks").fetchall()
    }
    captured_at = datetime.combine(snap_date, time(15, 30), tzinfo=JST)
    no_trade = 0
    with conn.cursor() as cur:
        for row in rows:
            if market != "東証" and row.code in same_day \
                    and not (registered.get(row.code) or "").startswith(
                        market):
                continue  # 東証優先。他市場は補完だけする
            close = row.close
            prev_close = row.prev_close
            if not row.traded:
                no_trade += 1
                carried = prev_closes.get(row.code, same_day.get(row.code))
                close = carried
                if prev_close is None:
                    prev_close = carried
            cur.execute(
                _UPSERT_SQL,
                (row.code, snap_date, close, prev_close, row.open,
                 row.high, row.low, row.volume),
            )
            if row.code in registered and close is not None:
                cur.execute(
                    "DELETE FROM price_points"
                    " WHERE code = %s AND captured_at = %s",
                    (row.code, captured_at),
                )
                cur.execute(
                    "INSERT INTO price_points(code, captured_at, price,"
                    " day_high, day_low, volume)"
                    " VALUES (%s,%s,%s,%s,%s,%s)",
                    (row.code, captured_at, close, row.high, row.low,
                     row.volume),
                )
    _store_master(conn, market, snap_date, rows)
    return {"row_count": len(rows), "no_trade_count": no_trade}


def _store_master(conn, market, snap_date, rows):
    """相場表由来マスタを市場ごとの最新取り込み分に置き換える。

    既存分より古い日付の取り込みではマスタを巻き戻さない
    （価格スナップショットは呼び出し側で従来どおり入る）。
    呼び出し側がコミットし、失敗時は全体をロールバックする。
    """
    current = conn.execute(
        "SELECT MAX(snap_date) AS snap_date FROM quotation_master"
        " WHERE market = %s", (market,)).fetchone()
    if current["snap_date"] is not None \
            and snap_date < current["snap_date"]:
        return
    conn.execute(
        "DELETE FROM quotation_master WHERE market = %s", (market,))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO quotation_master(code, market, segment,"
            " category, industry, short_name, snap_date)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s)",
            [(row.code, market, row.segment, row.category,
              row.industry, row.short_name, snap_date) for row in rows])


def record_import(conn, market, snap_date, *, status, row_count,
                  no_trade_count, error, source, file_hash):
    """取り込み結果を1件記録する。呼び出し側がコミットする。"""
    conn.execute(
        "INSERT INTO quotation_imports(market, snap_date, status,"
        " row_count, no_trade_count, error, source, file_hash)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (market, snap_date, status, row_count, no_trade_count, error,
         source, file_hash),
    )


def already_imported(conn, market, file_hash):
    """同じ内容のファイルが成功済みかどうか（冪等判定）。"""
    if not file_hash:
        return False
    row = conn.execute(
        "SELECT 1 FROM quotation_imports"
        " WHERE market = %s AND file_hash = %s AND status = 'success'"
        " LIMIT 1",
        (market, file_hash),
    ).fetchone()
    return row is not None


def latest_imports(conn):
    """市場ごとの最新取り込み結果を MARKETS 順で返す。

    未取り込みの市場は status=None の行として返す（サマリー画面で
    全市場を同じ形式で表示するため）。
    """
    latest = {}
    for row in conn.execute(
        "SELECT DISTINCT ON (market) market, snap_date, status,"
        " row_count, no_trade_count, error, source, created_at"
        " FROM quotation_imports ORDER BY market, id DESC"
    ).fetchall():
        latest[row["market"]] = row
    result = []
    for market in MARKETS:
        row = latest.get(market)
        if row is None:
            result.append({
                "market": market, "snap_date": None, "status": None,
                "row_count": None, "no_trade_count": None,
                "error": None, "source": None, "created_at": None,
            })
        else:
            result.append(dict(row))
    return result
