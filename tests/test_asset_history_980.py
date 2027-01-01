"""Issue #980: サマリー画面の資産の推移グラフ。

- 株式と投資信託を1つのグラフに積み上げ面で出す（青=株式・
  緑=投資信託、上端の線は緑）。合計取得額は破線、売買・積立の
  段差には◆を付ける。現金・年金資産は入れない。
- 株式評価額は日次スナップショットと保有イベントから再構成し、
  価格の記録がある日以降だけ出す（過去価格に現在の保有を当てた
  試算は出さない）。投資信託は日次記録を始めた日以降だけ出す。
- 期間タブは株価推移と同じ並びで初期3か月。期間はCookieで保存し、
  URL明示指定が保存値より優先する（フィルタ保持 #910 と同じ方式）。
- 期間統計は株式と投資信託の両方がある範囲で計算し、増減は
  「期間中の増減（売買含む）」として運用成果と誤認させない。
"""
from datetime import date

from conftest import (
    freeze_investment_trust_time,
    run_alembic,
    run_alembic_upgrade,
)

from app.core.asset_history import (
    DEFAULT_PERIOD,
    build_asset_history,
    resolve_period,
)


def _stock(day, value, acquisition):
    return {"date": day, "value": value, "acquisition": acquisition}


def _fund(day, value, acquisition):
    return {"date": day, "value": value, "acquisition": acquisition}


def test_default_period_is_three_months():
    assert DEFAULT_PERIOD == "3m"


def test_resolve_period_url_wins_over_cookie():
    assert resolve_period("1m", "1y") == "1m"
    assert resolve_period(None, "1y") == "1y"
    assert resolve_period(None, None) == "3m"
    # 不正な値は保存なしとして扱い、初期表示へ落とす
    assert resolve_period("3y", "1y") == "1y"
    assert resolve_period(None, "bogus") == "3m"


def test_stacked_series_and_stats_from_fund_record_start():
    stock = [
        _stock(date(2026, 12, 28), 100000, 90000),
        _stock(date(2026, 12, 29), 110000, 90000),
        _stock(date(2026, 12, 30), 120000, 100000),
    ]
    fund = [
        _fund(date(2026, 12, 29), 50000, 45000),
        _fund(date(2026, 12, 30), 56000, 50000),
    ]
    events = [{"date": date(2026, 12, 30), "label": "買付",
               "amount": 10000}]
    hist = build_asset_history(stock, fund, events, "all")
    assert hist["dates"] == ["2026-12-28", "2026-12-29", "2026-12-30"]
    # 投資信託は記録開始前は出さず、合計は株式だけになる
    assert hist["fund_values"] == [None, 50000, 56000]
    assert hist["total_values"] == [100000, 160000, 176000]
    assert hist["acquisition_values"] == [90000, 135000, 150000]
    # 買付の日と、投資信託の取得額が増えた日（積立）に◆が付く
    assert hist["markers"] == [False, False, True]
    labels = [e["label"] for e in hist["events"][2]]
    assert labels == ["買付", "積立"]
    # 期間統計は両方がある範囲（記録開始日以降）で計算する
    stats = hist["stats"]
    assert stats["from"] == "2026-12-29"
    assert stats["to"] == "2026-12-30"
    assert stats["first_value"] == 160000
    assert stats["current_value"] == 176000
    assert stats["change"] == 16000
    assert stats["profit"] == 26000
    assert stats["profit_rate"] == 26000 / 150000 * 100


def test_no_fund_records_means_stock_only_complete():
    stock = [_stock(date(2026, 12, 29), 100000, 90000),
             _stock(date(2026, 12, 30), 110000, 90000)]
    hist = build_asset_history(stock, [], [], "all")
    assert hist["fund_values"] == [0, 0]
    assert hist["stats"]["from"] == "2026-12-29"
    assert hist["stats"]["change"] == 10000


def test_unknown_fund_is_missing_not_zero():
    stock = [_stock(date(2026, 12, 30), 100000, 90000)]
    hist = build_asset_history(stock, None, [], "all")
    assert hist["fund_values"] == [None]
    assert hist["stats"]["from"] is None
    assert hist["stats"]["current_value"] is None


def test_period_filter_anchors_to_latest_date():
    stock = [_stock(date(2025, 1, 6), 50000, 40000),
             _stock(date(2026, 12, 30), 100000, 90000)]
    hist = build_asset_history(stock, [], [], "3m")
    assert hist["dates"] == ["2026-12-30"]
    hist_all = build_asset_history(stock, [], [], "all")
    # 10日を超える空白では線を切る
    assert hist_all["dates"] == ["2025-01-06", "", "2026-12-30"]
    assert hist_all["total_values"][1] is None


def test_sell_and_fund_decrease_markers():
    stock = [_stock(date(2026, 12, 29), 100000, 90000),
             _stock(date(2026, 12, 30), 80000, 70000)]
    fund = [_fund(date(2026, 12, 29), 50000, 45000),
            _fund(date(2026, 12, 30), 30000, 25000)]
    events = [{"date": date(2026, 12, 30), "label": "売却",
               "amount": 22000}]
    hist = build_asset_history(stock, fund, events, "all")
    assert hist["markers"] == [False, True]
    labels = [e["label"] for e in hist["events"][1]]
    assert labels == ["売却", "解約"]


def test_empty_is_well_formed():
    hist = build_asset_history([], [], [], "3m")
    assert hist["dates"] == []
    assert hist["stats"]["from"] is None
    assert hist["period"] == "3m"


# ------------------------------------------------------------ DB 経由

def _seed(db):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('1111', 'テスト電気', '東証')")
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('1111', '特定', 'テスト証券', 950, 200)")
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, abs_shares, abs_avg_price) VALUES"
        " ('1111', '特定', 'テスト証券', 'baseline', 'manual',"
        "  DATE '2026-12-01', 100, 900)")
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, delta_shares, price) VALUES"
        " ('1111', '特定', 'テスト証券', 'buy', 'buy_lot',"
        "  DATE '2026-12-29', 100, 1000)")
    for day, close in (("2026-12-28", 1000), ("2026-12-29", 1100),
                       ("2026-12-30", 1200)):
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " volume) VALUES ('1111', %s, %s, 100)", (day, close))
    db.execute(
        "INSERT INTO investment_trust_daily_records(record_date,"
        " evaluation_amount_yen, acquisition_amount_yen) VALUES"
        " (DATE '2026-12-29', 50000, 45000),"
        " (DATE '2026-12-30', 52000, 45000)")
    db.commit()


def test_asset_history_api_reconstructs_stock_and_fund(db, client):
    _seed(db)
    res = client.get("/api/v1/summary/asset-history",
                     params={"period": "all"})
    assert res.status_code == 200
    body = res.json()
    assert body["dates"] == ["2026-12-28", "2026-12-29", "2026-12-30"]
    # 買い増し前は100株、買い増し後は200株で評価する
    assert body["stock_values"] == [100000, 220000, 240000]
    assert body["fund_values"] == [None, 50000, 52000]
    assert body["total_values"] == [100000, 270000, 292000]
    # 合計取得額は株式（平均取得単価×株数）と投資信託の合計
    assert body["acquisition_values"] == [90000, 235000, 235000]
    assert body["markers"] == [False, True, False]
    assert body["events"][1][0] == {"label": "買付", "amount": 100000}
    assert body["stats"]["from"] == "2026-12-29"


def test_asset_history_api_rejects_unknown_period(db, client):
    res = client.get("/api/v1/summary/asset-history",
                     params={"period": "3y"})
    assert res.status_code == 400


def test_summary_page_shows_section_above_industry(db, client):
    _seed(db)
    res = client.get("/summary")
    assert res.status_code == 200
    text = res.text
    assert "資産の推移" in text
    assert text.index("資産の推移") < text.index("保有銘柄の業種別比率")
    for label in ("1か月", "3か月", "6か月", "1年", "2年", "5年",
                  "10年", "15年", "20年", "全期間"):
        assert label in text
    for label in ("株式", "投資信託", "合計取得額", "◆",
                  "対象期間", "期首評価額", "現在評価額",
                  "期間中の増減（売買含む）", "現在の損益額", "損益率"):
        assert label in text
    assert "上端＝合計" not in text
    assert 'id="asset-history-chart"' in text
    # Chart.js の読み込みは1回だけ（業種別比率と共用）
    assert text.count("chart.umd.min.js") == 1


def test_summary_single_fund_record_shows_band(db, client):
    # Issue #996: 投資信託の記録が1日分だけだと点が右端で切れて
    # 入っていないように見えるため、その日の位置に縦の帯と点で
    # 出す描画と、その説明が画面に入っていること。
    _seed(db)
    db.execute("DELETE FROM investment_trust_daily_records")
    db.execute(
        "INSERT INTO investment_trust_daily_records(record_date,"
        " evaluation_amount_yen, acquisition_amount_yen) VALUES"
        " (DATE '2026-12-30', 50000, 45000)")
    db.commit()
    text = client.get("/summary").text
    assert "縦の帯" in text
    assert "fundSinglePoint" in text


def test_summary_period_cookie_and_url_priority(db, client):
    _seed(db)
    client.cookies.set("period_asset-history", "1y")
    text = client.get("/summary").text
    assert 'class="tab active" data-period="1y"' in text
    # URL明示指定が保存値より優先する
    text = client.get("/summary", params={"period": "1m"}).text
    assert 'class="tab active" data-period="1m"' in text


def test_fund_mutations_record_daily_total(db, monkeypatch):
    from app.core.investment_trusts import (
        create_investment_trust,
        delete_investment_trust,
        update_investment_trust,
    )

    freeze_investment_trust_time(monkeypatch)
    item = create_investment_trust(
        db, fund_name="テストファンド", broker="テスト証券",
        account_type=None, distribution_course=None, units=100000,
        base_price_yen=11000, avg_acquisition_amount_yen=10000,
        monthly_distribution_yen=None)
    row = db.execute(
        "SELECT * FROM investment_trust_daily_records").fetchone()
    assert row["record_date"] == date(2026, 12, 23)
    assert row["evaluation_amount_yen"] == 110000
    assert row["acquisition_amount_yen"] == 100000
    update_investment_trust(
        db, item["id"], fund_name="テストファンド", broker="テスト証券",
        account_type=None, distribution_course=None, units=200000,
        base_price_yen=11000, avg_acquisition_amount_yen=10000,
        monthly_distribution_yen=None)
    row = db.execute(
        "SELECT * FROM investment_trust_daily_records").fetchone()
    assert row["evaluation_amount_yen"] == 220000
    delete_investment_trust(db, item["id"])
    row = db.execute(
        "SELECT * FROM investment_trust_daily_records").fetchone()
    assert row["evaluation_amount_yen"] == 0
    assert row["acquisition_amount_yen"] == 0


def test_daily_record_upsert_is_idempotent(db):
    from app.core.investment_trusts import (
        record_investment_trust_daily_total,
    )

    db.execute(
        "INSERT INTO investment_trusts(fund_name, broker, account_type,"
        " distribution_course, units, base_price_yen, base_date,"
        " avg_acquisition_amount_yen, monthly_distribution_yen) VALUES"
        " ('テストファンド', 'テスト証券', NULL, NULL, 100000, 11000,"
        "  DATE '2026-12-23', 10000, NULL)")
    db.commit()
    record_investment_trust_daily_total(db, date(2026, 12, 23))
    record_investment_trust_daily_total(db, date(2026, 12, 23))
    rows = db.execute(
        "SELECT * FROM investment_trust_daily_records").fetchall()
    assert len(rows) == 1
    assert rows[0]["evaluation_amount_yen"] == 110000


def test_migration_starts_daily_record(scratch_db_dict):
    from conftest import test_db_url

    scratch_url = test_db_url().rsplit("/", 1)[0] + "/" + \
        scratch_db_dict.info.dbname
    run_alembic(scratch_url, "upgrade", "0068_drop_is_holding")
    scratch_db_dict.execute(
        "INSERT INTO investment_trusts(fund_name, broker, account_type,"
        " distribution_course, units, base_price_yen, base_date,"
        " avg_acquisition_amount_yen, monthly_distribution_yen) VALUES"
        " ('テストファンド', 'テスト証券', NULL, NULL, 100000, 11000,"
        "  DATE '2026-12-23', 10000, NULL)")
    scratch_db_dict.commit()
    run_alembic_upgrade(scratch_url)
    row = scratch_db_dict.execute(
        "SELECT * FROM investment_trust_daily_records").fetchone()
    assert row is not None
    assert row["evaluation_amount_yen"] == 110000
    assert row["acquisition_amount_yen"] == 100000


def test_baseline_correction_step_has_marker(db, client):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('1111', 'テスト電気', '東証')")
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('1111', '特定', 'テスト証券', 900, 150)")
    for day, shares in (("2026-12-01", 100), ("2026-12-29", 150)):
        db.execute(
            "INSERT INTO holding_events(code, account_type, broker,"
            " kind, source_type, event_date, abs_shares,"
            " abs_avg_price) VALUES ('1111', '特定', 'テスト証券',"
            " 'baseline', 'manual', %s, %s, 900)", (day, shares))
    for day in ("2026-12-28", "2026-12-29", "2026-12-30"):
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " volume) VALUES ('1111', %s, 1000, 100)", (day,))
    db.commit()
    body = client.get("/api/v1/summary/asset-history",
                      params={"period": "all"}).json()
    assert body["stock_values"] == [100000, 150000, 150000]
    assert body["markers"] == [False, True, False]
    assert body["events"][1][0] == {
        "label": "保有状態の訂正", "amount": 45000}


def test_nightly_record_does_not_overwrite_same_day(db):
    from app.core.investment_trusts import (
        record_investment_trust_daily_total,
        record_investment_trust_daily_total_if_started,
    )

    db.execute(
        "INSERT INTO investment_trusts(fund_name, broker, account_type,"
        " distribution_course, units, base_price_yen, base_date,"
        " avg_acquisition_amount_yen, monthly_distribution_yen) VALUES"
        " ('テストファンド', 'テスト証券', NULL, NULL, 100000, 11000,"
        "  DATE '2026-12-23', 10000, NULL)")
    db.commit()
    record_investment_trust_daily_total(db, date(2026, 12, 23))
    db.commit()
    # 深夜に保有を更新しても、夜間バッチが前日の記録を
    # 新しい合計で上書きしない
    db.execute("UPDATE investment_trusts SET units = 200000")
    db.commit()
    record_investment_trust_daily_total_if_started(
        db, date(2026, 12, 23))
    db.commit()
    row = db.execute(
        "SELECT * FROM investment_trust_daily_records").fetchone()
    assert row["evaluation_amount_yen"] == 110000
    # 記録が無い日は夜間バッチで残る
    record_investment_trust_daily_total_if_started(
        db, date(2026, 12, 24))
    db.commit()
    rows = db.execute(
        "SELECT * FROM investment_trust_daily_records"
        " ORDER BY record_date").fetchall()
    assert [r["evaluation_amount_yen"] for r in rows] == [110000, 220000]


def test_leading_zero_days_are_trimmed():
    stock = [_stock(date(2026, 10, 1), 0, 0),
             _stock(date(2026, 10, 2), 0, 0),
             _stock(date(2026, 12, 30), 100000, 90000)]
    hist = build_asset_history(stock, [], [], "all")
    assert hist["dates"] == ["2026-12-30"]


def test_same_label_events_are_aggregated_per_day():
    stock = [_stock(date(2026, 12, 29), 100000, 90000),
             _stock(date(2026, 12, 30), 80000, 70000)]
    events = [
        {"date": date(2026, 12, 30), "label": "売却", "amount": 10000},
        {"date": date(2026, 12, 30), "label": "売却", "amount": None},
        {"date": date(2026, 12, 30), "label": "売却", "amount": 5000},
    ]
    hist = build_asset_history(stock, [], events, "all")
    assert hist["events"][1] == [{"label": "売却", "amount": 15000}]


def test_first_baseline_registration_has_marker(db, client):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('1111', 'テスト電気', '東証')")
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('1111', '特定', 'テスト証券', 900, 100)")
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, abs_shares, abs_avg_price) VALUES"
        " ('1111', '特定', 'テスト証券', 'baseline', 'manual',"
        "  DATE '2026-12-29', 100, 900)")
    for day in ("2026-12-28", "2026-12-29", "2026-12-30"):
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " volume) VALUES ('1111', %s, 1000, 100)", (day,))
    db.commit()
    body = client.get("/api/v1/summary/asset-history",
                      params={"period": "all"}).json()
    # 記録開始前の0の日は出さず、段差の日には◆が付く
    assert body["dates"] == ["2026-12-29", "2026-12-30"]
    assert body["markers"] == [True, False]
    assert body["events"][0][0] == {
        "label": "保有状態の記録開始", "amount": 90000}
