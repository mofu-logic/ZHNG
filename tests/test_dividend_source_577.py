"""Issue #577: 配当予想の表示元を日次スナップショットに一元化する。

- 配当予想の表示元は「最新開示の配当予想」という1つの入口
  （日次スナップショット履歴の中で開示日が最も新しい配当予想）。
  銘柄詳細・配当・優待マスタ画面・保有銘柄一覧（サマリーの
  配当変化を含む）・購入候補・データ更新・AI相談文脈・
  配当・優待マスタAPIはそこだけを見る。
- マスタ（dividend_benefits）に残るのは優待の手入力とマスタ画面に
  出す銘柄の登録の役割で、配当列
  （dividend_forecast／dividend_auto／dividend_disc_date）は
  削除する。削除前にマスタ値は別行としてスナップショットへ移し
  （既存行は書き換えない）、開示日未記録の値も失わず移行前の
  表示を保つ。
- J-Quants反映はマスタへ二重保存せず、保有＋候補＋マスタ登録
  銘柄のスナップショットだけを更新する。配当変化は反映前の
  「最新開示の配当予想」と比べて記録し、古い開示の反映では
  新しい実効日の値を上書きも変化記録もしない。
- 指標（PER・PBR・自己資本比率・時価総額・ROE）と配当の
  読み取りは、項目ごとに値のある直近行を返す読み口
  current_indicators VIEW に寄せる。相場表取り込みから夜間
  バッチまでの間、最新行に終値しか無くても候補・詳細で
  空欄にならない。価格依存指標は表示時に再計算しない。
- J-Quants反映の対象は登録銘柄全体とし、登録時に解決済みの
  配当・指標も日次スナップショットへ保存する（日次
  スナップショットが表示データのマスターデータ）。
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


def test_same_value_without_disc_date_does_not_hide_disc_date(client, db):
    """同値の開示日NULL行が前後に並んでも開示日表示が消えない。

    本番の実例（1301）: 開示日付き160円の行の前後に、同値で
    開示日NULLの行が並ぶと、NULL行の実効日（行の日付）が開示日
    より新しく選ばれ、開示日が「―」になっていた。同値なら
    開示日付き行を優先する。値が異なる開示日NULL行（移行した
    マスタ値など）は従来どおり実効日で競い、表示を保つ。
    """
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('1301')")
    _seed_snapshot(db, "1301", "2026-12-15", close=3900, dividend=160)
    _seed_snapshot(db, "1301", "2026-12-16", close=3920, dividend=160)
    _seed_snapshot(db, "1301", "2026-12-17", close=3950,
                   dividend=160, disc_date="2026-08-07")
    _seed_snapshot(db, "1301", "2026-12-18", close=4000, dividend=160)
    _seed_stock(db, code="9999")
    _seed_snapshot(db, "9999", "2026-12-17", close=1000,
                   dividend=10, disc_date="2026-01-01")
    _seed_snapshot(db, "9999", "2026-12-18", close=1000, dividend=99)
    db.commit()

    page = client.get("/stocks/1301").text
    assert "160" in page
    assert "2026-08-07" in page
    from app.core.dividend_forecast import latest_dividend
    selected = latest_dividend(db, "1301")
    assert selected["value"] == 160.0
    assert selected["disc_date"] == date(2026, 8, 7)
    selected = latest_dividend(db, "9999")
    assert selected["value"] == 99.0
    assert selected["disc_date"] is None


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


# -------------------------------------- マイグレーション（レビュー要対応）

def _seed_legacy_master(db, code, value, disc_date):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト', '東証')", (code,))
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_disc_date) VALUES (%s, %s, %s)",
        (code, value, disc_date))


def _seed_legacy_snapshot(db, code, snap_date, close, dividend,
                          disc_date, yield_pct, per):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " dividend_forecast, dividend_disc_date, dividend_yield, per)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (code, snap_date, close, dividend, disc_date, yield_pct, per))


def _snapshot_rows(db, code):
    return db.execute(
        "SELECT snap_date, close_price, dividend_forecast,"
        " dividend_disc_date, dividend_yield, per"
        " FROM daily_snapshots WHERE code = %s ORDER BY snap_date",
        (code,)).fetchall()


def test_migration_preserves_master_dividend_without_disc_date(
        scratch_db_dict):
    """開示日NULLのマスタ値は失われず、移行前の表示（マスタ値）を保つ。

    スナップショットに開示日付き配当があっても、開示日未記録の
    マスタ値は別行として移し、入口はその値を返す。既存行は
    書き換えない。
    """
    db = scratch_db_dict
    run_alembic(scratch_db_url(db.info.dbname),
                "upgrade", "0031_drop_buy_purchase_date")
    _seed_legacy_master(db, "1111", 99, None)
    _seed_legacy_snapshot(db, "1111", "2026-12-18", 1000, 10,
                          "2026-01-01", 1.0, 10)
    db.commit()

    run_alembic_upgrade(scratch_db_url(db.info.dbname))
    rows = _snapshot_rows(db, "1111")
    existing = [r for r in rows
                if r["snap_date"] == date(2026, 12, 18)]
    assert len(existing) == 1
    assert float(existing[0]["dividend_forecast"]) == 10.0
    assert existing[0]["dividend_disc_date"] == date(2026, 1, 1)
    assert float(existing[0]["dividend_yield"]) == 1.0
    assert float(existing[0]["per"]) == 10.0
    migrated = [r for r in rows
                if r["dividend_forecast"] is not None
                and float(r["dividend_forecast"]) == 99.0]
    assert len(migrated) == 1
    assert migrated[0]["dividend_disc_date"] is None
    assert migrated[0]["snap_date"] != date(2026, 12, 18)
    # 利回りは直近終値で計算した値、PERは移行行に持たない
    assert float(migrated[0]["dividend_yield"]) == 9.9
    assert migrated[0]["per"] is None
    from app.core.dividend_forecast import latest_dividend
    selected = latest_dividend(db, "1111")
    assert selected["value"] == 99.0
    assert selected["disc_date"] is None


def test_migration_inserts_newer_master_dividend_as_separate_row(
        scratch_db_dict):
    """開示日の新しいマスタ値は別行で移し、履歴行を上書きしない。"""
    db = scratch_db_dict
    run_alembic(scratch_db_url(db.info.dbname),
                "upgrade", "0031_drop_buy_purchase_date")
    _seed_legacy_master(db, "2222", 99, "2026-09-01")
    _seed_legacy_snapshot(db, "2222", "2026-12-18", 1000, 10,
                          "2026-01-01", 1.0, 10)
    db.commit()

    run_alembic_upgrade(scratch_db_url(db.info.dbname))
    rows = _snapshot_rows(db, "2222")
    existing = [r for r in rows
                if r["snap_date"] == date(2026, 12, 18)]
    assert len(existing) == 1
    assert float(existing[0]["dividend_forecast"]) == 10.0
    assert existing[0]["dividend_disc_date"] == date(2026, 1, 1)
    assert float(existing[0]["dividend_yield"]) == 1.0
    assert float(existing[0]["per"]) == 10.0
    migrated = [r for r in rows
                if r["dividend_forecast"] is not None
                and float(r["dividend_forecast"]) == 99.0]
    assert len(migrated) == 1
    assert migrated[0]["snap_date"] == date(2026, 9, 1)
    assert migrated[0]["dividend_disc_date"] == date(2026, 9, 1)
    assert float(migrated[0]["dividend_yield"]) == 9.9
    assert migrated[0]["per"] is None
    from app.core.dividend_forecast import latest_dividend
    selected = latest_dividend(db, "2222")
    assert selected["value"] == 99.0
    assert selected["disc_date"] == date(2026, 9, 1)


def test_migration_separate_row_collision_and_same_value(
        scratch_db_dict):
    """開示日の行が既にある場合も別日に移して値を失わない。

    開示日NULLのマスタ値が入口の現在値と同値なら、開示日表示を
    消さないよう移行行は作らない。
    """
    db = scratch_db_dict
    run_alembic(scratch_db_url(db.info.dbname),
                "upgrade", "0031_drop_buy_purchase_date")
    _seed_legacy_master(db, "3333", 99, "2026-09-01")
    _seed_legacy_snapshot(db, "3333", "2026-09-01", 900, 10,
                          "2026-01-01", 1.11, 9)
    _seed_legacy_snapshot(db, "3333", "2026-12-18", 1000, 10,
                          "2026-01-01", 1.0, 10)
    _seed_legacy_master(db, "4444", 99, None)
    _seed_legacy_snapshot(db, "4444", "2026-12-18", 1000, 99,
                          "2026-01-01", 9.9, 10)
    db.commit()

    run_alembic_upgrade(scratch_db_url(db.info.dbname))
    rows = _snapshot_rows(db, "3333")
    assert len(rows) == 3
    for snap_date, close in ((date(2026, 9, 1), 900),
                             (date(2026, 12, 18), 1000)):
        existing = [r for r in rows if r["snap_date"] == snap_date]
        assert len(existing) == 1
        assert float(existing[0]["close_price"]) == close
        assert float(existing[0]["dividend_forecast"]) == 10.0
    migrated = [r for r in rows
                if float(r["dividend_forecast"]) == 99.0]
    assert len(migrated) == 1
    assert migrated[0]["dividend_disc_date"] == date(2026, 9, 1)
    from app.core.dividend_forecast import latest_dividend
    assert latest_dividend(db, "3333")["value"] == 99.0

    rows = _snapshot_rows(db, "4444")
    assert len(rows) == 1
    selected = latest_dividend(db, "4444")
    assert selected["value"] == 99.0
    assert selected["disc_date"] == date(2026, 1, 1)


def test_apply_does_not_overwrite_newer_disclosure(db):
    """古い開示のJ-Quants反映で新しい開示の値を消さない。

    移行で入れた新しい開示の値や、開示日未記録で直近行にある
    値（実効日が反映開示日より新しい）は、古い開示の反映では
    上書きも配当変化の記録もしない。
    """
    from app.core.dividend_forecast import latest_dividend
    from app.jquants_apply import apply_jquants_updates
    _seed_fins(db, code="9999")
    _seed_fins(db, code="8888")
    for code, disc_date in (("9999", "2026-10-01"), ("8888", None)):
        _seed_stock(db, code=code)
        db.execute(
            "INSERT INTO dividend_benefits(code) VALUES (%s)", (code,))
        _seed_snapshot(db, code, "2026-12-18", close=1100,
                       dividend=99, disc_date=disc_date)
    db.commit()
    result = apply_jquants_updates(db, db, run_id=1)
    assert result["ok"] == 2
    for code in ("9999", "8888"):
        snap = db.execute(
            "SELECT dividend_forecast FROM daily_snapshots"
            " WHERE code = %s ORDER BY snap_date DESC LIMIT 1",
            (code,)).fetchone()
        assert float(snap["dividend_forecast"]) == 99.0
        assert latest_dividend(db, code)["value"] == 99.0
    changes = db.execute(
        "SELECT count(*) AS n FROM dividend_changes").fetchone()
    assert changes["n"] == 0


# -------------------------------------- 指標・配当の空欄の窓（追加決定）

def _seed_indicator_row(db, code, snap_date, close, prev_close=None,
                        dividend=None, disc_date=None, per=None,
                        pbr=None, pbr_disc=None, equity=None,
                        equity_disc=None, market_cap=None,
                        market_cap_disc=None, roe=None, roe_disc=None):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, dividend_forecast, dividend_disc_date, per,"
        " pbr, pbr_disc_date, equity_ratio, equity_ratio_disc_date,"
        " market_cap_m, market_cap_disc_date, roe, roe_disc_date)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s)",
        (code, snap_date, close, prev_close, dividend, disc_date, per,
         pbr, pbr_disc, equity, equity_disc, market_cap,
         market_cap_disc, roe, roe_disc))


def test_indicators_survive_quotation_import_window(client, db):
    """相場表取り込み直後（最新行の指標・配当が空）でも消えない。

    夜間バッチの反映までは最新行に終値しか無いため、候補・詳細の
    指標と配当は項目ごとに値のある直近行から出す。価格依存指標は
    表示時に再計算せず、直近の保存値をそのまま出す。
    """
    _seed_stock(db, code="9999")
    db.execute("INSERT INTO candidates(code) VALUES ('9999')")
    _seed_indicator_row(
        db, "9999", "2026-12-17", 1000, dividend=55,
        disc_date="2026-09-24", per=10, pbr=2.0,
        pbr_disc="2026-09-24", equity=42.5, equity_disc="2026-09-24",
        market_cap=9900, market_cap_disc="2026-09-24", roe=12.3,
        roe_disc="2026-09-24")
    # 相場表取り込み直後の行: 終値・前日終値だけ
    _seed_indicator_row(db, "9999", "2026-12-18", 1100,
                        prev_close=1000)
    db.commit()

    from app.core.candidates import list_candidate_rows
    rows = list_candidate_rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert float(row["per"]) == 10.0
    assert float(row["pbr"]) == 2.0
    assert row["pbr_disc_date"] == date(2026, 9, 24)
    assert float(row["equity_ratio"]) == 42.5
    assert float(row["roe"]) == 12.3
    assert float(row["dividend_forecast"]) == 55.0
    # フィルタも読み口の値で効く（空欄扱いで落ちない）
    filtered = list_candidate_rows(db, filters={"pbr_min": 1.5})
    assert [r["code"] for r in filtered] == ["9999"]

    listed = client.get("/api/v1/candidates").json()
    assert listed[0]["per"] == 10.0
    assert listed[0]["pbr"] == 2.0
    assert listed[0]["equity_ratio"] == 42.5
    assert listed[0]["roe"] == 12.3

    page = client.get("/stocks/9999").text
    assert "9,900" in page
    assert "42.50%" in page
    assert "12.30%" in page
    assert "2026-09-24" in page


def test_indicators_come_from_latest_row_having_each_item(client, db):
    """項目ごとに、値のある直近行から値と開示日を組で出す。"""
    _seed_stock(db, code="9999")
    db.execute("INSERT INTO candidates(code) VALUES ('9999')")
    _seed_indicator_row(
        db, "9999", "2026-12-15", 900, equity=40.0,
        equity_disc="2026-06-01", market_cap=8000,
        market_cap_disc="2026-06-01")
    _seed_indicator_row(
        db, "9999", "2026-12-17", 1000, per=10, pbr=2.0,
        pbr_disc="2026-09-24", roe=12.3, roe_disc="2026-09-24")
    _seed_indicator_row(db, "9999", "2026-12-18", 1100,
                        prev_close=1000)
    db.commit()

    from app.core.candidates import list_candidate_rows
    row = list_candidate_rows(db)[0]
    assert float(row["pbr"]) == 2.0
    assert row["pbr_disc_date"] == date(2026, 9, 24)
    assert float(row["equity_ratio"]) == 40.0
    assert row["equity_ratio_disc_date"] == date(2026, 6, 1)
    assert float(row["roe"]) == 12.3

    page = client.get("/stocks/9999").text
    assert "8,000" in page
    assert "2026-06-01" in page
    assert "2026-09-24" in page


# ---------------------- 反映対象の拡大と登録時保存（追加決定2）

def test_apply_updates_registered_only_stock(db):
    """登録銘柄全体が反映対象（保有・候補・マスタでなくても）。"""
    from app.jquants_apply import apply_jquants_updates
    _seed_fins(db)
    _seed_stock(db, code="9999")
    _seed_snapshot(db, "9999", "2026-12-18", close=1100,
                   dividend=50, disc_date="2026-05-01")
    db.commit()
    result = apply_jquants_updates(db, db, run_id=1)
    assert result["ok"] == 1
    snap = db.execute(
        "SELECT * FROM daily_snapshots WHERE code = '9999'"
        " ORDER BY snap_date DESC LIMIT 1").fetchone()
    assert float(snap["dividend_forecast"]) == 55.0
    assert snap["dividend_disc_date"] == date(2026, 9, 24)


def _resolved_fields():
    return {
        "業種": "卸売業",
        "1株配当（会社予想）": 55.0,
        "配当予想開示日": date(2026, 9, 24),
        "配当利回り（会社予想）": 5.0,
        "PER（会社予想）": 10.0,
        "PBR（実績）": 2.0,
        "PBR開示日": date(2026, 9, 24),
        "自己資本比率（実績）": 42.5,
        "自己資本比率開示日": date(2026, 9, 24),
        "時価総額": 9900.0,
        "時価総額開示日": date(2026, 9, 24),
        "ROE（実績）": 12.3,
        "ROE開示日": date(2026, 9, 24),
    }


def _fake_resolve(monkeypatch, module):
    async def fake(code, *, allow_no_price=False):
        return "東証", "テスト銘柄", 1100.0, _resolved_fields()
    monkeypatch.setattr(module, "fetch_one_quote", fake)


def _assert_saved_snapshot(db, code="9999"):
    snap = db.execute(
        "SELECT * FROM daily_snapshots WHERE code = %s"
        " ORDER BY snap_date DESC LIMIT 1", (code,)).fetchone()
    assert snap is not None
    assert float(snap["dividend_forecast"]) == 55.0
    assert snap["dividend_disc_date"] == date(2026, 9, 24)
    assert float(snap["dividend_yield"]) == 5.0
    assert float(snap["per"]) == 10.0
    assert float(snap["pbr"]) == 2.0
    assert float(snap["equity_ratio"]) == 42.5
    assert float(snap["market_cap_m"]) == 9900.0
    assert float(snap["roe"]) == 12.3
    return snap


def test_candidate_registration_saves_dividend_and_indicators(
        client, db, monkeypatch):
    """候補登録時に解決済みの配当・指標もスナップショットへ保存する。"""
    from app.routes import master as master_routes
    _seed_snapshot(db, "9999", "2026-12-18", close=1100)
    db.commit()
    _fake_resolve(monkeypatch, master_routes)
    response = client.post("/api/v1/candidates", json={"code": "9999"})
    assert response.status_code == 201, response.text
    _assert_saved_snapshot(db)
    assert response.json()["dividend_forecast"] == 55.0


def test_master_registration_saves_dividend_without_snapshot(
        client, db, monkeypatch):
    """マスタ登録時、行が無くても配当・指標の行を作って保存する。

    登録直後の空欄を解消し、マスタのみ銘柄の配当が古いままに
    ならないようにする。
    """
    from app.routes import master as master_routes
    _fake_resolve(monkeypatch, master_routes)
    response = client.post("/api/v1/dividend-benefits",
                           json={"code": "9999"})
    assert response.status_code == 201, response.text
    snap = _assert_saved_snapshot(db)
    assert snap["snap_date"] == date(2026, 9, 24)
    assert response.json()["dividend_forecast"] == 55.0


def test_holding_registration_saves_dividend_and_indicators(
        client, db, monkeypatch):
    """保有登録（解決が走る入口）でも配当・指標を保存する。"""
    from app.routes import holdings as holdings_routes
    db.execute(
        "INSERT INTO brokers(name) VALUES ('テスト証券')"
        " ON CONFLICT(name) DO NOTHING")
    _seed_snapshot(db, "9999", "2026-12-18", close=1100)
    db.commit()
    _fake_resolve(monkeypatch, holdings_routes)
    response = client.post("/api/v1/holdings", json={
        "code": "9999", "broker": "テスト証券",
        "account_type": "特定", "avg_price": 900, "shares": 100})
    assert response.status_code == 201, response.text
    _assert_saved_snapshot(db)
