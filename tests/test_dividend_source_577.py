"""Issue #577: 配当予想の表示元を日次スナップショットに一元化する。

- 配当予想の表示元は「最新開示の配当予想」という1つの入口
  （日次スナップショット履歴の中で開示日が最も新しい配当予想）。
  銘柄詳細・配当・優待マスタ画面・保有銘柄一覧（サマリーの
  配当変化を含む）・購入候補・データ更新・AI相談文脈・
  配当・優待マスタAPIはそこだけを見る。
- マスタ（dividend_benefits）に残るのは優待の手入力とマスタ画面に
  出す銘柄の登録の役割で、配当列
  （dividend_forecast／dividend_auto／dividend_disc_date）は
  削除する。削除前に、スナップショット側に無い（または開示日が
  古い）マスタ値は最新スナップショット行へ移してから落とす。
- J-Quants反映はマスタへ二重保存せず、保有＋候補＋マスタ登録
  銘柄のスナップショットだけを更新する。配当変化は反映前の
  「最新開示の配当予想」と比べて記録する。
"""
from datetime import date

from conftest import run_alembic, run_alembic_upgrade, scratch_db_url
from test_jquants_487 import _row


def _seed_stock(db, code="1301", name="テスト銘柄"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name))


def _seed_snapshot(db, code, snap_date, close=None, dividend=None,
                   disc_date=None):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " dividend_forecast, dividend_disc_date)"
        " VALUES (%s, %s, %s, %s, %s)",
        (code, snap_date, close, dividend, disc_date))


# ------------------------------------------------------------ 銘柄詳細

def test_detail_shows_snapshot_dividend_without_master(client, db):
    """実例1301: マスタに無く候補のみでも詳細に配当予想が出る。"""
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('1301')")
    _seed_snapshot(db, "1301", "2026-12-18", close=4000,
                   dividend=160, disc_date="2026-08-07")
    db.commit()
    page = client.get("/stocks/1301").text
    assert "160" in page
    assert "2026-08-07" in page


def test_detail_uses_latest_disclosure_not_latest_row(client, db):
    """最新行の配当が空（相場表取り込み直後）でも最新開示を出す。

    開示日が古い値が新しい行に入っていても、開示日の新しい方を
    出す（将来のIR上書き層と同じ物差し）。
    """
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('1301')")
    _seed_snapshot(db, "1301", "2026-12-16", close=3900,
                   dividend=160, disc_date="2026-08-07")
    _seed_snapshot(db, "1301", "2026-12-17", close=3950,
                   dividend=100, disc_date="2026-02-01")
    _seed_snapshot(db, "1301", "2026-12-18", close=4000)
    db.commit()
    page = client.get("/stocks/1301").text
    assert "160" in page
    assert "2026-08-07" in page


# ------------------------------------------------- マスタ・一覧・API・AI

def test_master_dashboard_api_ai_use_snapshot_dividend(client, db):
    _seed_stock(db, code="9999")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', '特定', 800, 100)")
    db.execute("INSERT INTO dividend_benefits(code) VALUES ('9999')")
    _seed_snapshot(db, "9999", "2026-12-18", close=1000,
                   dividend=55, disc_date="2026-09-24")
    db.commit()

    master = client.get("/master").text
    assert "55" in master
    assert "2026-09-24" in master

    dashboard = client.get("/").text
    # 年間配当予想 55円 × 100株
    assert "5,500" in dashboard

    body = client.get("/api/v1/dividend-benefits/9999").json()
    assert body["dividend_forecast"] == 55.0
    assert body["dividend_disc_date"] == "2026-09-24"
    assert "dividend_auto" not in body

    from app.core.ai_context import _benefit_lines, _collect_dividend
    selected = _collect_dividend(db, "9999")
    assert selected["value"] == 55.0
    assert selected["disc_date"] == date(2026, 9, 24)
    assert "J-Quants" in selected["source"]
    assert "配当マスタ" not in selected["source"]
    text = "\n".join(_benefit_lines(db, "9999", price=1000.0))
    assert "55" in text
    assert "開示日: 2026-09-24" in text


def test_ai_context_without_master_or_benefit(client, db):
    """マスタも優待も無い候補銘柄でもAI文脈に配当が出る。"""
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('1301')")
    _seed_snapshot(db, "1301", "2026-12-18", close=4000,
                   dividend=160, disc_date="2026-08-07")
    db.commit()
    from app.core.ai_context import _benefit_lines
    text = "\n".join(_benefit_lines(db, "1301", price=4000.0))
    assert "160" in text
    assert "未登録" not in text


def test_candidates_and_data_keep_dividend_on_new_row(client, db):
    """最新行の配当が空でも候補・データ更新で配当が消えない。"""
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('1301')")
    _seed_snapshot(db, "1301", "2026-12-17", close=3950,
                   dividend=160, disc_date="2026-08-07")
    _seed_snapshot(db, "1301", "2026-12-18", close=4000)
    db.commit()
    candidates = client.get("/candidates").text
    assert "160" in candidates
    assert "2026-08-07" in candidates
    data = client.get("/data").text
    assert "160" in data
    assert "2026-08-07" in data


# ------------------------------------------------------------ J-Quants反映

def _seed_fins(db, code="9999", dividend="55", disc="2026-09-24"):
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    ensure_jquants_schema(db)
    row = _row(code=code + "0", disc_date=disc, FEPS="110",
               FDivAnn=dividend)
    store_rows(db, parse_fins_payload({"data": [row]}))
    db.commit()


def test_apply_updates_master_only_stock_snapshot(db):
    """マスタ登録のみ（保有・候補でない）銘柄も反映対象になる。"""
    from app.jquants_apply import apply_jquants_updates
    _seed_fins(db)
    _seed_stock(db, code="9999")
    db.execute("INSERT INTO dividend_benefits(code) VALUES ('9999')")
    _seed_snapshot(db, "9999", "2026-12-18", close=1100,
                   dividend=50, disc_date="2026-05-01")
    _seed_snapshot(db, "9999", "2026-12-19", close=1100)
    db.commit()
    result = apply_jquants_updates(db, db, run_id=1)
    assert result["ok"] == 1
    snap = db.execute(
        "SELECT * FROM daily_snapshots WHERE code = '9999'"
        " ORDER BY snap_date DESC LIMIT 1").fetchone()
    assert float(snap["dividend_forecast"]) == 55.0
    assert snap["dividend_disc_date"] == date(2026, 9, 24)
    # 配当変化は反映前の最新開示（50円）と比べて記録する。
    # 最新行の配当が空でも変化を取りこぼさない。
    change = db.execute(
        "SELECT * FROM dividend_changes WHERE code = '9999'").fetchone()
    assert change is not None
    assert float(change["old_div"]) == 50.0
    assert float(change["new_div"]) == 55.0


# ------------------------------------------------------------ マイグレーション

def _columns(conn, table):
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s",
        (table,)).fetchall()
    return {r["column_name"] for r in rows}


def test_migration_backfills_master_dividend_then_drops(scratch_db_dict):
    db = scratch_db_dict
    run_alembic(scratch_db_url(db.info.dbname),
                "upgrade", "0031_drop_buy_purchase_date")
    assert "dividend_auto" in _columns(db, "dividend_benefits")
    # 9999: スナップショットに配当が無いマスタのみの値 → 移す
    # 8888: スナップショットの開示日の方が新しい → 上書きしない
    # 7777: スナップショット行自体が無い → 行を作って移す
    for code in ("9999", "8888", "7777"):
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, 'テスト', '東証')", (code,))
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto, dividend_disc_date) VALUES"
        " ('9999', 40, 40, '2026-05-01'),"
        " ('8888', 30, 30, '2026-05-01'),"
        " ('7777', 20, 20, '2026-05-01')")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('9999', '2026-12-18', 1000)")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " dividend_forecast, dividend_disc_date)"
        " VALUES ('8888', '2026-12-18', 1000, 35, '2026-09-01')")
    db.commit()

    run_alembic_upgrade(scratch_db_url(db.info.dbname))
    cols = _columns(db, "dividend_benefits")
    for name in ("dividend_forecast", "dividend_auto",
                 "dividend_disc_date"):
        assert name not in cols
    assert "code" in cols and "created_on" in cols
    rows = {
        r["code"]: r for r in db.execute(
            "SELECT code, dividend_forecast, dividend_disc_date"
            " FROM daily_snapshots"
            " WHERE dividend_forecast IS NOT NULL").fetchall()}
    assert float(rows["9999"]["dividend_forecast"]) == 40.0
    assert rows["9999"]["dividend_disc_date"] == date(2026, 5, 1)
    assert float(rows["8888"]["dividend_forecast"]) == 35.0
    assert float(rows["7777"]["dividend_forecast"]) == 20.0
    # マスタ登録自体は残る
    codes = {r["code"] for r in db.execute(
        "SELECT code FROM dividend_benefits").fetchall()}
    assert codes == {"9999", "8888", "7777"}


def test_fresh_schema_has_no_master_dividend_columns(scratch_db_dict):
    run_alembic_upgrade(scratch_db_url(scratch_db_dict.info.dbname))
    cols = _columns(scratch_db_dict, "dividend_benefits")
    for name in ("dividend_forecast", "dividend_auto",
                 "dividend_disc_date"):
        assert name not in cols
