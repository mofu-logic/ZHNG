"""Issue #948: 銘柄詳細の年次推移グラフとPERの手当て。

- 旧「指標」の節を削り、同じ位置に「年次推移」を置く。冒頭の
  「直近の指標」5枚は時価総額→自己資本比率→PBR→PER（会社
  予想）→ROEの順で、値と開示日を出す。
- 説明は「？」へ寄せ、出典依存の説明は入れず、データがない
  場合の見え方を説明する。
- グラフ系列は欠損年を空欄（None）にし、会社予想は実績の翌年
  に1年分だけ置く。予想のない系列も年の位置をそろえる。
- PERは予想EPSの開示日を保持し、配当予想の有無と切り離して
  更新する。最新予想で計算できない場合は古い値を出さない。
"""
from datetime import date

from app.core.annual_trend import build_annual_trend


def _period(year, values, absent=(), segment=None, standard="japanese"):
    period = {
        "period_end": date(year, 3, 31),
        "accounting_standard": standard,
        "values": values,
        "absent_items": list(absent),
    }
    if segment is not None:
        period["segment_sales"] = segment
    return period


_BASE = {
    "net_sales": 100_000_000_000,
    "operating_income": 10_000_000_000,
    "gross_profit": 40_000_000_000,
    "profit_attributable_to_owners": 8_000_000_000,
    "operating_cash_flow": 12_000_000_000,
    "investing_cash_flow": -5_000_000_000,
    "financing_cash_flow": -4_000_000_000,
    "dividend_per_share": 50,
    "basic_eps": 100,
    "dividends_paid": -4_000_000_000,
    "treasury_stock_purchase": -1_000_000_000,
    "cash_and_cash_equivalents": 30_000_000_000,
    "shareholders_equity": 60_000_000_000,
    "valuation_and_translation_adjustments": 5_000_000_000,
    "total_assets": 100_000_000_000,
    "issued_shares": 100_000_000,
    "treasury_shares": 10_000_000,
    "current_assets": 50_000_000_000,
    "current_liabilities": 25_000_000_000,
}


def test_series_calculations_and_forecast_alignment():
    periods = [_period(2025, dict(_BASE)), _period(2026, dict(_BASE))]
    forecast = {
        "period_end": date(2027, 3, 31),
        "sales": 110_000_000_000,
        "operating_income": 11_000_000_000,
        "eps": 110,
        "dividend_annual": 55,
    }
    trend = build_annual_trend(
        periods, forecast, {date(2026, 3, 31): 1000.0})
    assert trend["labels"] == ["2025年3月期", "2026年3月期",
                                "2027年3月期"]
    assert trend["forecast_index"] == 2
    s = trend["series"]
    assert s["sales"] == [100_000_000_000, 100_000_000_000,
                           110_000_000_000]
    assert s["gross_margin"] == [40.0, 40.0, None]
    assert s["operating_margin"] == [10.0, 10.0, None]
    assert s["net_margin"] == [8.0, 8.0, None]
    assert s["fcf"] == [7_000_000_000, 7_000_000_000, None]
    assert s["dividend_per_share"] == [50, 50, 55]
    assert s["eps"] == [100, 100, 110]
    assert s["dividends_paid"] == [4_000_000_000] * 2 + [None]
    assert s["treasury_purchase"] == [1_000_000_000] * 2 + [None]
    assert s["total_return_ratio"] == [62.5, 62.5, None]
    assert s["roa"] == [8.0, 8.0, None]
    assert round(s["roe"][0], 4) == round(
        8_000_000_000 / 65_000_000_000 * 100, 4)
    assert round(s["doe"][0], 4) == round(
        4_000_000_000 / 65_000_000_000 * 100, 4)
    bps = 65_000_000_000 / 90_000_000
    assert round(s["bps"][0], 4) == round(bps, 4)
    assert s["equity_ratio"] == [65.0, 65.0, None]
    assert s["current_ratio"] == [200.0, 200.0, None]
    assert s["pbr"][0] is None
    assert round(s["pbr"][1], 4) == round(1000.0 / bps, 4)
    assert s["pbr"][2] is None
    assert s["market_cap"] == [None, 90_000_000_000, None]
    assert trend["units"]["sales"]["label"] == "億円"
    rows = trend["table"]["rows"]
    assert rows[-1]["forecast"] is True
    assert "―" in rows[-1]["cells"]
    assert rows[0]["cells"][0] == "1,000"


def test_missing_year_and_absent_items_are_blank():
    values = dict(_BASE)
    del values["treasury_shares"]
    periods = [
        _period(2024, dict(_BASE)),
        _period(2026, values, absent=["treasury_shares",
                                      "treasury_stock_purchase"]),
    ]
    trend = build_annual_trend(periods, None, {})
    assert trend["labels"] == ["2024年3月期", "2025年3月期",
                                "2026年3月期"]
    assert trend["forecast_index"] is None
    s = trend["series"]
    assert s["sales"][1] is None
    assert s["bps"][2] is None
    assert s["treasury_purchase"][2] == 0
    assert s["total_return_ratio"][2] == 50.0


def test_negative_profit_blanks_total_return_ratio():
    values = dict(_BASE, profit_attributable_to_owners=-1_000_000_000)
    trend = build_annual_trend([_period(2026, values)], None, {})
    assert trend["series"]["total_return_ratio"] == [None]
    assert trend["series"]["net_margin"] == [-1.0]


def test_segment_uses_generic_names_and_shares():
    segment = {
        "total_external_sales": 100_000_000_000,
        "segments": [
            {"member_key": "AlphaBusinessMember",
             "kind": "reportable", "external_sales": 60_000_000_000},
            {"member_key": "BetaBusinessMember",
             "kind": "reportable", "external_sales": 30_000_000_000},
            {"member_key": "OtherMember", "kind": "other",
             "external_sales": 10_000_000_000},
            {"member_key": "ReconcilingItemsMember",
             "kind": "reconciling", "external_sales": -1_000_000_000},
        ],
    }
    trend = build_annual_trend(
        [_period(2026, dict(_BASE), segment=segment)], None, {})
    seg = trend["segment"]
    assert seg is not None
    assert seg["period_label"] == "2026年3月期"
    names = [row["name"] for row in seg["rows"]]
    assert names == ["セグメント1", "セグメント2", "その他"]
    assert [row["share_text"] for row in seg["rows"]] == [
        "60.0%", "30.0%", "10.0%"]


def test_segment_missing_is_none():
    trend = build_annual_trend([_period(2026, dict(_BASE))], None, {})
    assert trend["segment"] is None
    empty = {"total_external_sales": None, "segments": []}
    trend = build_annual_trend(
        [_period(2026, dict(_BASE), segment=empty)], None, {})
    assert trend["segment"] is None


def test_forecast_not_after_actual_is_not_added():
    forecast = {"period_end": date(2026, 3, 31), "sales": 1,
                "operating_income": 1, "eps": 1, "dividend_annual": 1}
    trend = build_annual_trend(
        [_period(2026, dict(_BASE))], forecast, {})
    assert trend["labels"] == ["2026年3月期"]
    assert trend["forecast_index"] is None


def _seed_detail(db):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " dividend_forecast, dividend_disc_date, per, per_disc_date,"
        " pbr, pbr_disc_date, equity_ratio, equity_ratio_disc_date,"
        " market_cap_m, market_cap_disc_date, roe, roe_disc_date)"
        " VALUES ('9999', '2026-12-18', 1000, 50, '2026-11-10',"
        " 10.0, '2026-11-10', 1.25, '2026-06-26', 65.0,"
        " '2026-06-26', 90000, '2026-06-26', 12.3, '2026-06-26')")
    db.commit()


def test_detail_annual_trend_section(client, db):
    _seed_detail(db)
    page = client.get("/stocks/9999").text
    assert "年次推移" in page
    assert "直近の指標" in page
    assert "PBRの開示日" not in page
    positions = [page.index(label) for label in (
        "時価総額", "自己資本比率", "PBR", "PER（会社予想）", "ROE")]
    assert positions == sorted(positions)
    assert "J-Quants" not in page
    assert "12週間" not in page
    assert "データがない年は" in page


def test_per_updates_without_dividend_and_clears_when_invalid(db):
    """配当予想が無くてもPERを更新し、計算できない最新予想では
    古いPERを残さず、予想EPSの開示日を保持する。"""
    from app.edinet_financial_store import ensure_financial_schema
    from app.jquants_apply import apply_jquants_updates
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    from test_jquants_487 import _row

    ensure_financial_schema(db)
    ensure_jquants_schema(db)
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price, per)"
        " VALUES ('9999', '2026-12-18', 1000, 99.0)")
    row = _row(code="99990", disc_date="2026-11-01", FEPS="100",
               FDivAnn="", FDivFY="")
    store_rows(db, parse_fins_payload({"data": [row]}))
    db.commit()
    result = apply_jquants_updates(db, db, run_id=1)
    assert result["ng"] == 0
    snap = db.execute(
        "SELECT per, per_disc_date FROM daily_snapshots"
        " WHERE code = '9999'").fetchone()
    assert float(snap["per"]) == 10.0
    assert snap["per_disc_date"] == date(2026, 11, 1)

    row = _row(code="99990", disc_no="2", disc_date="2026-12-01",
               FEPS="-5", FDivAnn="", FDivFY="")
    store_rows(db, parse_fins_payload({"data": [row]}))
    db.commit()
    result = apply_jquants_updates(db, db, run_id=2)
    assert result["ng"] == 0
    view = db.execute(
        "SELECT per FROM current_indicators"
        " WHERE code = '9999'").fetchone()
    assert view["per"] is None
    snap = db.execute(
        "SELECT per_disc_date FROM daily_snapshots"
        " WHERE code = '9999' ORDER BY snap_date DESC"
        " LIMIT 1").fetchone()
    assert snap["per_disc_date"] == date(2026, 12, 1)


# ------------------------------------------------------------ 読み込み

class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class _FakeConn:
    """解析用DB・本体DBの読み口を差し替えるフェイク。"""

    def __init__(self, tables, periods=(), forecast_row=None,
                 bars=(), snapshots=()):
        self.tables = tables
        self.periods = list(periods)
        self.forecast_row = forecast_row
        self.bars = list(bars)
        self.snapshots = list(snapshots)

    def execute(self, sql, params=()):
        if "to_regclass" in sql:
            name = params[0].removeprefix("public.")
            return _FakeResult(
                [{"reg": name if name in self.tables else None}])
        if "edinet_financial_series" in sql:
            return _FakeResult(self.periods)
        if "jquants_fins_summary" in sql:
            return _FakeResult(
                [self.forecast_row] if self.forecast_row else [])
        if "jquants_daily_bars" in sql:
            return _FakeResult(self.bars)
        if "daily_snapshots" in sql:
            return _FakeResult(self.snapshots)
        raise AssertionError(sql)


def test_load_annual_trend_from_analysis(monkeypatch):
    from contextlib import contextmanager

    from app.core import annual_trend_load

    period = _period(2026, dict(_BASE))
    forecast_row = {
        "disc_no": "1", "code": "99990", "stock_code": "9999",
        "disc_date": date(2026, 11, 10), "disc_time": None,
        "doc_type": None, "cur_per_type": "2Q",
        "cur_fy_start": date(2026, 4, 1),
        "cur_fy_end": date(2027, 3, 31),
        "nxt_fy_start": None, "nxt_fy_end": None,
        "f_sales": 110_000_000_000, "f_op": 11_000_000_000,
        "f_np": None, "f_eps": 110, "f_div_ann": 55,
        "f_div_fy": None, "nx_f_sales": None, "nx_f_op": None,
        "nx_f_np": None, "nx_f_eps": None, "nx_f_div_ann": None,
        "nx_f_div_fy": None, "dividend_disc_date": date(2026, 11, 10),
    }
    analysis = _FakeConn(
        {"edinet_financial_series", "jquants_fins_summary",
         "jquants_daily_bars"},
        periods=[period], forecast_row=forecast_row,
        bars=[{"bar_date": date(2026, 3, 30), "close": 900}])
    main = _FakeConn(
        set(),
        snapshots=[{"snap_date": date(2026, 3, 31),
                    "close_price": 1000}])

    @contextmanager
    def fake_conn():
        yield analysis

    monkeypatch.setattr(
        annual_trend_load, "analysis_db_conn", fake_conn)
    trend = annual_trend_load.load_annual_trend(main, "9999")
    assert trend["labels"] == ["2026年3月期", "2027年3月期"]
    # 期末株価は本体スナップショットを優先する
    assert trend["series"]["market_cap"][0] == 90_000_000_000


def test_load_annual_trend_without_analysis(monkeypatch):
    from app.core import annual_trend_load

    def broken():
        raise RuntimeError("unavailable")

    monkeypatch.setattr(
        annual_trend_load, "analysis_db_conn", broken)
    trend = annual_trend_load.load_annual_trend(
        _FakeConn(set()), "9999")
    assert trend["labels"] == []
    assert trend["segment"] is None


def test_ifrs_equity_and_small_money_unit():
    values = dict(_BASE, net_sales=5_000_000,
                  operating_income=500_000)
    trend = build_annual_trend(
        [_period(2026, values, standard="ifrs")], None, {})
    # IFRSの自己資本は親会社帰属持分そのまま
    assert trend["series"]["equity_ratio"] == [60.0]
    assert trend["units"]["sales"]["label"] == "百万円"
