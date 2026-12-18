"""データ更新画面（/data）と手動取得の入口（/fetch、/api/fetch-status）。

main.py から切り出した画面ハンドラ（Issue #441）。取得ロックと
fetch_all の実体は main.py が所有する（手動取得と夜間バッチが同じ
ロックを共有し、テストが main._fetch_lock / main.fetch_all を
差し替える接点になっている）ため、ここでは呼び出し時点で現在の
実体を引く getter を注入して router を組み立てる。main.py を
import する方向は作らない。
"""
from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import fetch_service
from app.db import db
from app.settings import app_config
from app.templating import templates


def make_router(*, get_fetch_lock, get_fetch_all):
    """取得ロックと fetch_all の getter を注入して router を作る。"""
    router = APIRouter()

    @router.get("/data", response_class=HTMLResponse)
    def data_page(request: Request):
        with db() as conn:
            runs = conn.execute(
                "SELECT * FROM fetch_runs ORDER BY id DESC LIMIT 3"
            ).fetchall()
            prices = _latest_prices(conn, None, None)
            daily = conn.execute(
                """
                SELECT snap_date, count(*) AS codes FROM daily_snapshots
                GROUP BY snap_date ORDER BY snap_date DESC LIMIT 3
                """
            ).fetchall()
            fetch_start_time = app_config(conn)["fetch_start_time"]
        fetch_refusal = None
        if runs:
            fetch_refusal = fetch_service.refusal_reason_from_note(
                runs[0]["note"]
            )
        runs_out = []
        for r in runs:
            d = dict(r)
            note = d.get("note") or ""
            d["kind"] = "自動取得" if note.startswith("batch") else "手動取得"
            if d.get("ok_count") is not None:
                d["result"] = f"成功 {d['ok_count']}件 ／ 失敗 {d['ng_count'] or 0}件"
            elif d.get("finished_at") is not None:
                d["result"] = "中断"
            else:
                d["result"] = "―"
            runs_out.append(d)
        return templates.TemplateResponse(
            request,
            "data.html",
            dict(
                runs=runs_out, prices=prices, daily=daily,
                fetching=get_fetch_lock().locked(), fetch_start_time=fetch_start_time,
                fetch_refusal=fetch_refusal,
            ),
        )


    _DATA_SELECT_SQL = """
        SELECT p.code, s.name, p.price, p.captured_at,
               ds.dividend_forecast, ds.dividend_yield,
               ds.dividend_disc_date
        FROM (SELECT DISTINCT ON (code) code, price, captured_at
              FROM price_points ORDER BY code, captured_at DESC) p
        LEFT JOIN stocks s ON s.code = p.code
        LEFT JOIN (SELECT DISTINCT ON (code) code, dividend_forecast,
                          dividend_yield, dividend_disc_date
                   FROM daily_snapshots ORDER BY code, snap_date DESC) ds
          ON ds.code = p.code
    """

    # ソート列キー -> ORDER BY 式（ホワイトリスト方式、配当マスタの
    # _SORT_SQL と同じ型）。文字列列は C 照合でコードポイント順に合わせる。
    # 配当・利回りが無い銘柄の並び位置は NULL の既定の扱いに任せる。
    _DATA_SORT_SQL = {
        "code": 'p.code COLLATE "C"',
        "name": 'COALESCE(s.name, \'\') COLLATE "C"',
        "price": "p.price",
        "dividend": "ds.dividend_forecast",
        "dividend_yield": "ds.dividend_yield",
        "dividend_disc_date": "ds.dividend_disc_date",
        "captured_at": "p.captured_at",
    }


    def _data_order_sql(sort_key, sort_dir):
        expr = _DATA_SORT_SQL.get(sort_key or "")
        if expr is None:
            return " ORDER BY p.code"
        direction = "DESC" if sort_dir == "desc" else "ASC"
        return f" ORDER BY {expr} {direction}, p.code"


    def _latest_prices(conn, sort_key, sort_dir):
        """最新の取得値（銘柄ごとの直近の価格と、直近スナップショットの
        配当・利回り）を取得する。既定の並びは銘柄コード順。"""
        return conn.execute(
            _DATA_SELECT_SQL + _data_order_sql(sort_key, sort_dir)
        ).fetchall()


    @router.get("/data/rows", response_class=HTMLResponse)
    def data_rows(request: Request):
        """ソート条件でサーバ側（DB）を並べ替えた行フラグメント。"""
        qp = request.query_params
        with db() as conn:
            prices = _latest_prices(
                conn, qp.get("sort") or "", qp.get("dir") or "")
        return templates.TemplateResponse(
            request, "data_rows.html", dict(prices=prices),
        )


    @router.get("/api/fetch-status")
    def fetch_status():
        with db() as conn:
            run = conn.execute(
                "SELECT id, done_count, total_count, ok_count, ng_count, finished_at"
                " FROM fetch_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if run is None:
            return {"running": False}
        return {
            "running": get_fetch_lock().locked(),
            "done": run["done_count"] or 0,
            "total": run["total_count"] or 0,
            "ok": run["ok_count"],
            "ng": run["ng_count"],
            "finished": run["finished_at"] is not None,
        }


    @router.post("/fetch")
    def fetch_now(background: BackgroundTasks):
        background.add_task(get_fetch_all(), "manual")
        return RedirectResponse("/data", status_code=303)

    return router
