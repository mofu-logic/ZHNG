"""Issue #441: price_points テーブル廃止と現在値 VIEW への置き換え。

合意済み仕様（2026-12-20、ろじさん決定。このファイルが実行可能な形）:

1. price_points テーブルは廃止する。day_high / day_low / volume は
   削除確定で、VIEW にも持ち込まない（日次の高値・安値・出来高は
   daily_snapshots 側が正）。
2. 現在値は daily_snapshots 由来の VIEW が銘柄ごとに返す。値は
   終値（close_price）が入っている直近の snap_date の終値で、
   取得日時はその snap_date の 15:30 JST（相場表取り込みが
   captured_at に固定していた時刻と同じ）。直近行の終値が無い
   （売買なしで引き継ぎ元も無い等）場合は、それより前の終値を
   現在値とし、取得日時もその終値の日付に合わせる。終値が
   一度も無い銘柄は VIEW に行を持たない。
   VIEW 名・列名は実装担当が最終決定するため、このファイルでは
   名前を固定せず、daily_snapshots を参照する VIEW を発見して
   振る舞い（銘柄ごとに1行・最新終値・15:30 JST）だけを固定する。
   列名は読み取り側変更最小の price / captured_at を基本とし、
   close_price / price_at 等の同義名も許す。
3. 読み取り側（保有株一覧・配当/優待マスタ・データ更新・
   サマリーの価格未取得件数・購入候補・銘柄詳細・AI相談文脈・
   資産の評価額・業種別集計）は VIEW の現在値を使う。現在値が
   無い銘柄の扱いは現行維持（表示は「―」／未取得、評価額と
   利回りの計算からは除く）。
4. データ更新画面の「最新の取得値」は登録銘柄（stocks）の行だけを
   出す。daily_snapshots には全銘柄分が入るため、未登録銘柄まで
   一覧に出さない。登録銘柄で現在値が無いものは行を出し、
   現在値と取得日時は「―」とする。
5. 書き込み側の二重保存は除去する。相場表取り込みと購入候補
   登録は price_points へ書かない（候補登録は daily_snapshots も
   書かない従来どおりで、現在値は取り込み済みスナップショット
   から読む）。
6. マイグレーションは Alembic 新規リビジョンで VIEW 作成＋
   テーブル削除。downgrade で値は戻らない旨は実装側が明記する
   （このファイルでは upgrade head の到達状態だけを固定する）。
"""
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from conftest import seed_settings, seed_dividend

from app.core import ai_context
from app.core.assets import holdings_value_yen
from app.core.candidates import candidates_at_target, list_candidate_rows
from app.core.industry import industry_breakdown

JST = ZoneInfo("Asia/Tokyo")
REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "web" / "app"

_PRICE_COLUMNS = ("price", "close_price", "current_price")
_CAPTURED_COLUMNS = ("captured_at", "price_at", "as_of", "fetched_at")


# ---------------------------------------------------------------- helpers

def _seed_stock(db, code, name="テスト銘柄", industry=None):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, '東証', %s)",
        (code, name, industry),
    )


def _seed_holding(db, code, avg_price=800, shares=100):
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', %s, %s)",
        (code, avg_price, shares),
    )


def _seed_snapshot(db, code, snap_date, close_price, prev_close=None):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES (%s, %s, %s, %s)",
        (code, snap_date, close_price, prev_close),
    )


def _seed_priced_holding(db):
    """9999: 12-17 終値1,100が最新終値。12-18 は終値なし
    （前日終値1,000だけある）ため、現在値は 12-17 の 1,100 で
    取得日時は 2026-12-17 15:30 JST になるはず。"""
    _seed_stock(db, "9999", industry="銀行業")
    _seed_holding(db, "9999")
    _seed_snapshot(db, "9999", "2026-12-16", 1000, prev_close=990)
    _seed_snapshot(db, "9999", "2026-12-17", 1100, prev_close=1000)
    _seed_snapshot(db, "9999", "2026-12-18", None, prev_close=1000)
    db.commit()


def _daily_snapshot_views(db):
    """daily_snapshots を参照する VIEW の名前一覧を返す。"""
    rows = db.execute(
        "SELECT c.relname AS name, pg_get_viewdef(c.oid) AS definition"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relkind = 'v'"
    ).fetchall()
    return [
        r["name"] for r in rows
        if "daily_snapshots" in (r["definition"] or "")
    ]


def _view_columns(db, view):
    rows = db.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s",
        (view,),
    ).fetchall()
    return {r["column_name"] for r in rows}


def _current_price_view(db):
    views = _daily_snapshot_views(db)
    assert views, (
        "daily_snapshots 由来の現在値 VIEW がありません"
        "（price_points テーブルの置き換え先）"
    )
    # 複数ある場合は price/captured_at 相当の列を持つものを選ぶ。
    for view in views:
        cols = _view_columns(db, view)
        if "code" in cols and any(c in cols for c in _PRICE_COLUMNS):
            return view, cols
    raise AssertionError(
        f"現在値 VIEW に code と価格列がありません: {views}"
    )


# ---------------------------------------------------------------- schema

def test_price_points_table_is_replaced_by_view(db):
    row = db.execute(
        "SELECT relkind FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relname = 'price_points'"
    ).fetchone()
    assert row is None or row["relkind"] != "r", (
        "price_points が実テーブルのまま残っています"
        "（廃止して daily_snapshots 由来 VIEW に置き換えるはず）"
    )
    view, cols = _current_price_view(db)
    # 削除確定の列は VIEW にも持ち込まない。
    for dropped in ("day_high", "day_low", "volume"):
        assert dropped not in cols, (
            f"現在値 VIEW {view} に削除確定の {dropped} があります"
        )


def test_view_returns_latest_close_at_1530_jst(db):
    _seed_priced_holding(db)
    _seed_stock(db, "8888", name="別銘柄")
    _seed_snapshot(db, "8888", "2026-12-15", 500, prev_close=490)
    # 終値が一度も無い銘柄は行を持たない。
    _seed_stock(db, "7777", name="価格なし銘柄")
    _seed_snapshot(db, "7777", "2026-12-18", None, prev_close=300)
    db.commit()

    view, cols = _current_price_view(db)
    price_col = next(c for c in _PRICE_COLUMNS if c in cols)
    captured_col = next(
        (c for c in _CAPTURED_COLUMNS if c in cols), None)
    assert captured_col is not None, (
        f"現在値 VIEW {view} に取得日時の列がありません: {sorted(cols)}"
    )
    rows = db.execute(
        f'SELECT code, "{price_col}" AS price,'
        f' "{captured_col}" AS captured_at FROM "{view}"'
        " WHERE code IN ('9999', '8888', '7777')"
    ).fetchall()
    by_code = {r["code"]: r for r in rows}
    assert set(by_code) == {"9999", "8888"}, (
        f"現在値 VIEW の行が銘柄ごとに1行になっていません: {rows}"
    )
    assert float(by_code["9999"]["price"]) == 1100
    assert by_code["9999"]["captured_at"].astimezone(JST) == datetime(
        2026, 12, 17, 15, 30, tzinfo=JST)
    assert float(by_code["8888"]["price"]) == 500
    assert by_code["8888"]["captured_at"].astimezone(JST) == datetime(
        2026, 12, 15, 15, 30, tzinfo=JST)


def test_app_code_does_not_write_price_points():
    """書き込み側の二重保存（相場表取り込み・候補登録経路）が
    残っていないこと。読み取りの参照は VIEW 名次第で残ってよい。"""
    pattern = re.compile(
        r"\b(INSERT\s+INTO|DELETE\s+FROM|UPDATE)\s+price_points\b",
        re.IGNORECASE,
    )
    offenders = []
    for path in sorted(APP_DIR.rglob("*.py")):
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], (
        f"price_points への書き込みが残っています: {offenders}"
    )


# ---------------------------------------------------------------- 読み取り側

def test_dashboard_shows_snapshot_close_and_1530(client, db):
    seed_settings(db)
    _seed_priced_holding(db)
    page = client.get("/").text
    assert "1,100" in page
    assert "2026/12/17 15:30 時点" in page


def test_dashboard_priceless_holding_is_unfetched(client, db):
    seed_settings(db)
    _seed_stock(db, "7777", name="価格なし銘柄")
    _seed_holding(db, "7777")
    _seed_snapshot(db, "7777", "2026-12-18", None, prev_close=300)
    db.commit()
    page = client.get("/").text
    assert "現在値：未取得" in page


def test_data_page_lists_registered_only_with_priceless_row(client, db):
    seed_settings(db)
    _seed_priced_holding(db)
    # 未登録銘柄のスナップショットは一覧に出さない。
    _seed_snapshot(db, "6666", "2026-12-18", 700, prev_close=690)
    # 登録銘柄で現在値が無いものは行を出し、現在値・取得日時は ―。
    _seed_stock(db, "7777", name="価格なし銘柄")
    _seed_snapshot(db, "7777", "2026-12-18", None, prev_close=300)
    db.commit()
    page = client.get("/data").text
    assert "9999" in page and "1,100" in page
    assert "2026/12/17 15:30" in page
    assert "6666" not in page
    assert "7777" in page


def test_summary_priceless_count_uses_snapshot_close(client, db):
    seed_settings(db)
    _seed_priced_holding(db)
    _seed_stock(db, "7777", name="価格なし銘柄")
    _seed_holding(db, "7777")
    _seed_snapshot(db, "7777", "2026-12-18", None, prev_close=300)
    db.commit()
    page = client.get("/summary").text
    # 終値のある 9999 は数えず、終値の無い 7777 だけを数える。
    assert "反映されていない銘柄が1件あります" in page


def test_master_yield_uses_snapshot_close(client, db):
    _seed_stock(db, "9999")
    seed_dividend(db, "9999", 40)
    db.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " VALUES ('9999', 'あり')")
    _seed_snapshot(db, "9999", "2026-12-17", 1000, prev_close=990)
    db.commit()
    page = client.get("/master").text
    assert "4.00%" in page  # 40 ÷ 1,000


def test_assets_and_industry_use_snapshot_close(db):
    _seed_priced_holding(db)
    _seed_stock(db, "7777", name="価格なし銘柄", industry="銀行業")
    _seed_holding(db, "7777")
    _seed_snapshot(db, "7777", "2026-12-18", None, prev_close=300)
    db.commit()
    # 評価額は現在値のある 9999（1,100×100株）だけ。
    assert holdings_value_yen(db) == 110000
    rows = industry_breakdown(db)
    bank = [r for r in rows if r["industry"] == "銀行業"]
    assert len(bank) == 1
    assert float(bank[0]["value"]) == 110000
    assert bank[0]["count"] == 2  # 価格なしも保有行としては数える


def test_candidates_close_falls_back_to_earlier_close(db):
    _seed_stock(db, "9999", name="候補銘柄")
    db.execute(
        "INSERT INTO candidates(code, priority) VALUES ('9999', 'A')")
    db.execute(
        "INSERT INTO stock_judgments(code, target_price)"
        " VALUES ('9999', 950)")
    _seed_snapshot(db, "9999", "2026-12-17", 900, prev_close=920)
    _seed_snapshot(db, "9999", "2026-12-18", None, prev_close=950)
    db.commit()
    rows = list_candidate_rows(db)
    assert [r["code"] for r in rows] == ["9999"]
    # 直近行の終値が無くても、それより前の終値900が現在値。
    assert float(rows[0]["close_price"]) == 900
    reached = candidates_at_target(db)
    assert [r["code"] for r in reached] == ["9999"]
    assert float(reached[0]["close_price"]) == 900


def test_stock_detail_and_ai_context_use_earlier_close(client, db):
    seed_settings(db)
    _seed_priced_holding(db)
    page = client.get("/stocks/9999").text
    assert "1,100" in page
    ctx = ai_context.build_context(db, "9999")
    assert "現在値: 1,100円" in ctx
    assert "2026-12-17 15:30" in ctx
    # 前日終値は直近スナップショット（12-18）の prev_close。
    assert "前日終値: 1,000円" in ctx
