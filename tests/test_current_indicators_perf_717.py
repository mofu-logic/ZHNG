"""Issue #717: current_indicators の評価を速くする。

- 指標・配当の項目ごとに、値のある行だけの部分インデックス
  （(code, snap_date DESC)）があること。値のある行は全体の
  0.4%未満しかなく、インデックスが無いと項目ごとの
  「値のある直近行」の取得が銘柄の全行走査になる。
- 配当の選択の意味は変えない：最新開示と同値の開示日未記録行は
  競合から外れて開示日付き行が選ばれ、値の異なる未記録行は
  行の日付を実効日として競う。
"""
from datetime import date

_ITEMS = ("dividend_forecast", "per", "pbr", "equity_ratio",
          "market_cap_m", "roe")


def test_partial_indexes_for_indicator_items(db):
    rows = db.execute(
        "SELECT indexdef FROM pg_indexes"
        " WHERE tablename = 'daily_snapshots'").fetchall()
    defs = [r["indexdef"] for r in rows]
    for item in _ITEMS:
        assert any(
            "(code, snap_date DESC)" in d
            and f"WHERE ({item} IS NOT NULL)" in d
            for d in defs
        ), f"{item} の部分インデックスがありません: {defs}"


def _seed(db, code, snap_date, dividend=None, disc_date=None):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date,"
        " dividend_forecast, dividend_disc_date)"
        " VALUES (%s, %s, %s, %s)",
        (code, snap_date, dividend, disc_date))


def _dividend(db, code):
    return db.execute(
        "SELECT dividend_forecast, dividend_disc_date"
        " FROM current_indicators WHERE code = %s", (code,)).fetchone()


def test_same_value_undated_row_does_not_hide_disc_date(db):
    """最新開示と同値の未記録行が新しくても開示日付き行を選ぶ。"""
    _seed(db, "1301", "2026-12-16", dividend=160,
          disc_date="2026-08-07")
    _seed(db, "1301", "2026-12-18", dividend=160)
    db.commit()
    row = _dividend(db, "1301")
    assert float(row["dividend_forecast"]) == 160
    assert row["dividend_disc_date"] == date(2026, 8, 7)


def test_different_value_undated_row_competes_by_snap_date(db):
    """値の異なる未記録行は行の日付を実効日として競い、勝てば出る。"""
    _seed(db, "1301", "2026-12-16", dividend=160,
          disc_date="2026-08-07")
    _seed(db, "1301", "2026-12-18", dividend=200)
    db.commit()
    row = _dividend(db, "1301")
    assert float(row["dividend_forecast"]) == 200
    assert row["dividend_disc_date"] is None


def test_same_value_as_one_of_latest_disc_rows_is_excluded(db):
    """最新開示日に複数値がある場合、そのどれかと同値の未記録行も外れる。

    未記録行（同値・最新日）が外れるため、次点の未記録行
    （異なる値）が選ばれる。
    """
    _seed(db, "1301", "2026-12-10", dividend=160,
          disc_date="2026-08-07")
    _seed(db, "1301", "2026-12-11", dividend=170,
          disc_date="2026-08-07")
    _seed(db, "1301", "2026-12-17", dividend=200)
    _seed(db, "1301", "2026-12-18", dividend=170)
    db.commit()
    row = _dividend(db, "1301")
    assert float(row["dividend_forecast"]) == 200
    assert row["dividend_disc_date"] is None


def test_undated_only_rows_pick_latest_snap_date(db):
    """開示日付き行が無ければ未記録行のうち行の日付が最新のものを選ぶ。"""
    _seed(db, "1301", "2026-12-16", dividend=160)
    _seed(db, "1301", "2026-12-18", dividend=180)
    db.commit()
    row = _dividend(db, "1301")
    assert float(row["dividend_forecast"]) == 180
    assert row["dividend_disc_date"] is None
