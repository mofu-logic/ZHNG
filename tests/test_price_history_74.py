"""Issue #74: 銘柄詳細の株価推移グラフ。

- 日次終値（折れ線＋面）と出来高（下段の棒）を、株式相場表由来の
  日次スナップショットと蓄積した日足を接続して出す。
- 分割・併合の調整係数は「効力発生日に付く係数」であり、それより
  前の終値は係数の累積を掛けて分割後の水準へ換算する（実データで
  確認済み。係数をその日の終値へ掛ける形ではない）。
- 期間タブ（1か月〜全期間）の絞り込みと期間統計はサーバ側で計算
  する（ADR 008）。初期表示は1年。
- 保有時は平均取得単価の階段状の横線（変化した時点から新しい単価）、
  保有が無く購入候補のときは希望購入価格の横線を出す。
- データ欠損（終値なし・出来高0の引き継ぎ終値・長い空白）では
  線を切る。
"""
from datetime import date

import pytest
from conftest import test_db_url as _test_db_url
from hypothesis import given
from hypothesis import strategies as st

from app.core.price_history import (
    PERIODS,
    build_price_history,
    period_start,
)


def _snap(day, close, volume=1000):
    return {"snap_date": day, "close_price": close, "volume": volume}


def _bar(day, close, volume=1000, factor=1):
    return {"bar_date": day, "close": close, "volume": volume,
            "adj_factor": factor}


def test_periods_cover_agreed_tabs():
    assert [label for _key, label, _months in PERIODS] == [
        "1か月", "3か月", "6か月", "1年", "2年", "5年", "10年",
        "15年", "20年", "全期間",
    ]


def test_period_start_subtracts_calendar_months():
    assert period_start(date(2026, 12, 29), "1y") == date(2025, 12, 29)
    assert period_start(date(2026, 3, 31), "1m") == date(2026, 2, 28)
    assert period_start(date(2026, 12, 29), "all") is None


def test_merge_prefers_snapshot_and_fills_earlier_with_bars():
    snaps = [_snap(date(2026, 1, 5), 1100), _snap(date(2026, 1, 6), 1110)]
    bars = [_bar(date(2025, 12, 30), 1000), _bar(date(2026, 1, 5), 9999)]
    hist = build_price_history(snaps, bars, [], None, "all")
    assert hist["dates"] == ["2025-12-30", "2026-01-05", "2026-01-06"]
    assert hist["closes"] == [1000, 1100, 1110]
    assert hist["stats"]["from"] == "2025-12-30"
    assert hist["stats"]["to"] == "2026-01-06"
    assert hist["stats"]["high"] == 1110
    assert hist["stats"]["low"] == 1000
    assert hist["stats"]["change_pct"] == pytest.approx(11.0)


def test_split_factor_adjusts_earlier_close_and_volume():
    # 2026-03-30 に2分割（係数0.5が効力発生日に付く）。
    bars = [
        _bar(date(2026, 3, 27), 4000, volume=100),
        _bar(date(2026, 3, 30), 2100, volume=300, factor=0.5),
        _bar(date(2026, 3, 31), 2200, volume=200),
    ]
    hist = build_price_history([], bars, [], None, "all")
    # 分割前は分割後の水準へ換算され、段差にならない
    assert hist["closes"] == [2000, 2100, 2200]
    # 出来高も分割後の株数水準へ換算する
    assert hist["volumes"] == [200, 300, 200]


def test_missing_close_and_zero_volume_break_the_line():
    snaps = [
        _snap(date(2026, 1, 5), 1000),
        _snap(date(2026, 1, 6), None, volume=0),
        # 出来高0で前日終値を引き継いだ行は終値として扱わない
        _snap(date(2026, 1, 7), 1000, volume=0),
        _snap(date(2026, 1, 8), 1050),
    ]
    hist = build_price_history(snaps, [], [], None, "all")
    assert hist["closes"] == [1000, None, None, 1050]
    assert hist["volumes"] == [1000, 0, 0, 1000]


def test_long_gap_inserts_a_break_point():
    snaps = [_snap(date(2026, 1, 5), 1000),
             _snap(date(2026, 3, 2), 1100)]
    hist = build_price_history(snaps, [], [], None, "all")
    assert hist["closes"] == [1000, None, 1100]
    assert hist["dates"][1] == ""


def test_period_filter_anchors_to_latest_close():
    snaps = [_snap(date(2024, 6, 3), 500),
             _snap(date(2025, 12, 29), 1000),
             _snap(date(2026, 12, 29), 1200)]
    hist = build_price_history(snaps, [], [], None, "1y")
    assert hist["dates"] == ["2025-12-29", "", "2026-12-29"]
    assert hist["stats"]["change_pct"] == pytest.approx(20.0)
    hist_all = build_price_history(snaps, [], [], None, "all")
    assert hist_all["dates"][0] == "2024-06-03"


def test_avg_price_steps_switch_at_change_date():
    snaps = [_snap(date(2026, 1, 5), 1000),
             _snap(date(2026, 2, 2), 1100),
             _snap(date(2026, 3, 2), 1200)]
    steps = [(date(2026, 1, 20), 900.0), (date(2026, 2, 20), 950.0)]
    hist = build_price_history(snaps, [], steps, None, "all")
    assert hist["avg_prices"] == [None, None, 900.0, None, 950.0]
    assert hist["line_kind"] == "avg"
    assert hist["target_price"] is None


def test_avg_price_before_split_is_adjusted_too():
    bars = [_bar(date(2026, 3, 27), 4000),
            _bar(date(2026, 3, 30), 2100, factor=0.5)]
    steps = [(date(2026, 1, 5), 3800.0), (date(2026, 3, 30), 1900.0)]
    hist = build_price_history([], bars, steps, None, "all")
    assert hist["avg_prices"] == [1900.0, 1900.0]


def test_target_price_line_for_candidate():
    snaps = [_snap(date(2026, 1, 5), 1000)]
    hist = build_price_history(snaps, [], [], 800.0, "all")
    assert hist["line_kind"] == "target"
    assert hist["target_price"] == 800.0
    assert hist["avg_prices"] == [None]


def test_no_data_is_empty_but_well_formed():
    hist = build_price_history([], [], [], None, "1y")
    assert hist["dates"] == []
    assert hist["stats"] == {"from": None, "to": None, "high": None,
                             "low": None, "change_pct": None}
    assert hist["line_kind"] is None


# ------------------------------------------------------------ DB 経由

@pytest.fixture()
def bars_table(db, monkeypatch):
    """蓄積日足テーブルをテストDB内に用意し、解析用DBとして指す。"""
    from app.jquants_daily_bars import ensure_daily_bars_schema

    ensure_daily_bars_schema(db)
    db.execute("DELETE FROM jquants_daily_bars")
    db.commit()
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", _test_db_url())
    yield db
    db.rollback()
    db.execute("DELETE FROM jquants_daily_bars")
    db.commit()


def _seed_stock(db, code="1111"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト電気', '東証')", (code,))
    db.commit()


def test_price_history_api_connects_sources(db, client, bars_table):
    _seed_stock(db)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " volume) VALUES ('1111', DATE '2026-12-28', 1200, 500),"
        " ('1111', DATE '2026-12-29', 1250, 600)")
    db.execute(
        "INSERT INTO jquants_daily_bars(bar_date, code, stock_code,"
        " close, volume, adj_factor) VALUES"
        " (DATE '2025-01-06', '11110', '1111', 1000, 400, 1),"
        " (DATE '2026-12-29', '11110', '1111', 9999, 1, 1)")
    db.commit()
    res = client.get("/api/v1/stocks/1111/price-history",
                     params={"period": "all"})
    assert res.status_code == 200
    body = res.json()
    # 接続され、重なる日は相場表由来を正とする
    assert body["dates"][-2:] == ["2026-12-28", "2026-12-29"]
    assert body["closes"][0] == 1000
    assert body["closes"][-1] == 1250
    assert body["stats"]["high"] == 1250


def test_price_history_api_rejects_unknown_period(db, client):
    _seed_stock(db)
    res = client.get("/api/v1/stocks/1111/price-history",
                     params={"period": "3y"})
    assert res.status_code == 400


def test_price_history_api_unknown_stock_is_404(db, client):
    res = client.get("/api/v1/stocks/9999/price-history")
    assert res.status_code == 404


def test_avg_line_from_holding_events(db, client, bars_table):
    _seed_stock(db)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('1111', '特定', 'テスト証券', 950, 200)")
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, abs_shares, abs_avg_price) VALUES"
        " ('1111', '特定', 'テスト証券', 'baseline', 'manual',"
        "  DATE '2026-01-05', 100, 900)")
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, delta_shares, price) VALUES"
        " ('1111', '特定', 'テスト証券', 'buy', 'buy_lot',"
        "  DATE '2026-02-02', 100, 1000)")
    for day, close in (("2026-01-05", 1000), ("2026-01-06", 1010),
                       ("2026-02-02", 1100), ("2026-02-03", 1110)):
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " volume) VALUES ('1111', %s, %s, 100)", (day, close))
    db.commit()
    res = client.get("/api/v1/stocks/1111/price-history",
                     params={"period": "all"})
    body = res.json()
    assert body["line_kind"] == "avg"
    # 買い増しで平均取得単価が900→950へ切り替わる
    assert body["avg_prices"] == [900, 900, None, 950, 950]


def test_target_line_for_candidate_without_holding(db, client):
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('1111')")
    db.execute(
        "INSERT INTO stock_judgments(code, target_price)"
        " VALUES ('1111', 800)")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " volume) VALUES ('1111', DATE '2026-12-29', 1000, 100)")
    db.commit()
    res = client.get("/api/v1/stocks/1111/price-history",
                     params={"period": "all"})
    body = res.json()
    assert body["line_kind"] == "target"
    assert body["target_price"] == 800


def test_detail_page_shows_chart_section_after_current_price(
        db, client, bars_table):
    _seed_stock(db)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " volume) VALUES ('1111', DATE '2026-12-29', 1000, 100)")
    db.commit()
    res = client.get("/stocks/1111")
    assert res.status_code == 200
    text = res.text
    assert "株価推移" in text
    # 現在値の次、保有の状態の前に置く
    assert text.index("現在値") < text.index("株価推移")
    assert text.index("株価推移") < text.index("保有の状態")
    for label in ("1か月", "3か月", "6か月", "1年", "2年", "5年",
                  "10年", "15年", "20年", "全期間"):
        assert label in text
    for label in ("対象期間", "期間高値", "期間安値", "騰落率"):
        assert label in text
    assert 'id="price-history-chart"' in text


@pytest.mark.property
@given(
    latest=st.dates(min_value=date(2000, 1, 1),
                    max_value=date(2100, 12, 31)),
    period=st.sampled_from(
        [key for key, _label, months in PERIODS if months]),
)
def test_period_start_is_exact_months_before(latest, period):
    months = dict((key, m) for key, _label, m in PERIODS)[period]
    start = period_start(latest, period)
    assert start <= latest
    assert (latest.year - start.year) * 12 \
        + (latest.month - start.month) == months
    assert start.day <= latest.day


def test_avg_line_uses_corrected_baseline_date(db, client, bars_table):
    _seed_stock(db)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('1111', '特定', 'テスト証券', 900, 100)")
    baseline_id = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, abs_shares, abs_avg_price) VALUES"
        " ('1111', '特定', 'テスト証券', 'baseline', 'manual',"
        "  DATE '2026-01-05', 100, 900) RETURNING id").fetchone()["id"]
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, corrects_event_id) VALUES"
        " ('1111', '特定', 'テスト証券', 'baseline_correction',"
        "  'manual', DATE '2026-02-02', %s)", (baseline_id,))
    for day in ("2026-01-05", "2026-01-06", "2026-02-02"):
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " volume) VALUES ('1111', %s, 1000, 100)", (day,))
    db.commit()
    body = client.get(
        "/api/v1/stocks/1111/price-history",
        params={"period": "all"}).json()
    # 訂正後の発生日から平均取得単価の線が出る
    assert body["avg_prices"] == [None, None, None, 900]


def test_chartjs_loaded_once_on_detail_page():
    # Chart.js を二重に読み込むと後勝ちでインスタンス登録が
    # 初期化され、先に描いたグラフへ触れなくなる。銘柄詳細では
    # 株価推移節が先に読み込むため、年次推移節では読み込まない。
    from pathlib import Path

    templates = Path(__file__).resolve().parent.parent \
        / "web" / "app" / "templates"
    total = sum(
        (templates / name).read_text(encoding="utf-8")
        .count("chart.umd.min.js")
        for name in ("stock_detail.html",
                     "_price_history_section.html",
                     "_annual_trend_section.html"))
    assert total == 1
